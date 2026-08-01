"""Tests for how a portal session is obtained and kept alive.

The important behaviour is the fallback: when a stored refresh token is
rejected, a configured password must rebuild the session rather than leaving
the bot waiting for someone to paste a new token by hand.
"""

import httpx
import pytest

from bot.portal.auth import PortalAuthError, SupabaseSession

API = "https://api.recruit.thapar.edu"


def session_payload(refresh="new-refresh", access="new-access"):
    return {"access_token": access, "refresh_token": refresh, "expires_in": 3600}


class Recorder:
    """A transport that answers by grant_type and records what was asked."""

    def __init__(self, *, refresh_status=200, password_status=200):
        self.refresh_status = refresh_status
        self.password_status = password_status
        self.calls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        grant = request.url.params.get("grant_type")
        self.calls.append(grant)
        status = self.refresh_status if grant == "refresh_token" else self.password_status
        if status != 200:
            return httpx.Response(status, json={"error": "denied"}, request=request)
        token = "rotated" if grant == "refresh_token" else "from-password"
        return httpx.Response(200, json=session_payload(refresh=token), request=request)


def build(recorder, **kwargs):
    client = httpx.AsyncClient(transport=httpx.MockTransport(recorder))
    return SupabaseSession(api_url=API, anon_key="anon", client=client, **kwargs)


@pytest.mark.asyncio
class TestRefreshToken:
    async def test_a_valid_token_is_exchanged_for_an_access_token(self):
        recorder = Recorder()
        session = build(recorder, refresh_token="stored")
        assert await session.access_token() == "new-access"
        assert recorder.calls == ["refresh_token"]

    async def test_the_rotated_token_is_handed_back_for_persistence(self):
        saved = []
        session = build(Recorder(), refresh_token="stored", on_token_rotated=saved.append)
        await session.access_token()
        assert saved == ["rotated"]

    async def test_access_tokens_are_reused_until_they_near_expiry(self):
        recorder = Recorder()
        session = build(recorder, refresh_token="stored")
        await session.access_token()
        await session.access_token()
        assert recorder.calls == ["refresh_token"], "should not refresh twice"


@pytest.mark.asyncio
class TestPasswordFallback:
    async def test_a_rejected_token_falls_back_to_signing_in(self):
        recorder = Recorder(refresh_status=400)
        session = build(
            recorder, refresh_token="dead", email="s@thapar.edu", password="pw"
        )
        assert await session.access_token() == "new-access"
        assert recorder.calls == ["refresh_token", "password"]

    async def test_the_new_session_token_is_persisted(self):
        saved = []
        session = build(
            Recorder(refresh_status=400),
            refresh_token="dead",
            email="s@thapar.edu",
            password="pw",
            on_token_rotated=saved.append,
        )
        await session.access_token()
        assert saved[-1] == "from-password"

    async def test_signing_in_directly_when_there_is_no_token(self):
        recorder = Recorder()
        session = build(recorder, email="s@thapar.edu", password="pw")
        assert await session.access_token() == "new-access"
        assert recorder.calls == ["password"]

    async def test_without_a_password_a_dead_token_is_fatal(self):
        session = build(Recorder(refresh_status=400), refresh_token="dead")
        with pytest.raises(PortalAuthError, match="rejected the stored refresh token"):
            await session.access_token()

    async def test_a_wrong_password_is_reported_clearly(self):
        session = build(
            Recorder(refresh_status=400, password_status=400),
            refresh_token="dead",
            email="s@thapar.edu",
            password="wrong",
        )
        with pytest.raises(PortalAuthError, match="rejected the password"):
            await session.access_token()

    async def test_disabled_password_signin_is_reported_distinctly(self):
        session = build(
            Recorder(password_status=422), email="s@thapar.edu", password="pw"
        )
        with pytest.raises(PortalAuthError, match="password sign-in disabled"):
            await session.access_token()

    async def test_no_credentials_at_all_is_reported(self):
        session = build(Recorder())
        with pytest.raises(PortalAuthError, match="No usable credentials"):
            await session.access_token()


@pytest.mark.asyncio
async def test_headers_carry_both_the_anon_key_and_the_bearer_token():
    session = build(Recorder(), refresh_token="stored")
    headers = await session.headers()
    assert headers["apikey"] == "anon"
    assert headers["Authorization"] == "Bearer new-access"


class TestDescribeError:
    """The reason matters more than the status code: 400 covers a wrong
    password, an unconfirmed email and a disabled provider alike."""

    @pytest.mark.parametrize(
        "payload,expected",
        [
            ({"error_description": "Invalid login credentials"}, "Invalid login credentials"),
            ({"msg": "Email not confirmed"}, "Email not confirmed"),
            ({"message": "Signups not allowed"}, "Signups not allowed"),
            ({"error": "invalid_grant"}, "invalid_grant"),
            ({"code": "email_provider_disabled"}, "email_provider_disabled"),
        ],
    )
    def test_reads_whichever_key_supabase_used(self, payload, expected):
        from bot.portal.auth import describe_error

        response = httpx.Response(400, json=payload)
        assert describe_error(response) == expected

    def test_falls_back_to_the_status_code(self):
        from bot.portal.auth import describe_error

        assert describe_error(httpx.Response(400, json={})) == "HTTP 400"

    def test_handles_a_non_json_body(self):
        from bot.portal.auth import describe_error

        assert describe_error(httpx.Response(502, text="Bad Gateway")) == "Bad Gateway"


@pytest.mark.asyncio
async def test_the_server_reason_reaches_the_error_message():
    def transport(request):
        return httpx.Response(
            400, json={"error_description": "Invalid login credentials"}, request=request
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(transport))
    session = SupabaseSession(
        api_url=API, anon_key="anon", client=client, email="s@thapar.edu", password="pw"
    )
    with pytest.raises(PortalAuthError, match="Invalid login credentials"):
        await session.access_token()
