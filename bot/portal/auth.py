"""Keeps a live RecruitSage session using a Supabase refresh token.

RecruitSage signs students in with Google OAuth, which cannot be replayed from
a script. What *can* be replayed is the refresh token the browser stores after
that login: exchanging it yields a fresh access token, and the exchange returns
a new refresh token each time. Persisting that rotation is what lets the bot
stay signed in for months without another browser login.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import httpx

log = logging.getLogger(__name__)

# Refresh a little before expiry so a long request cannot straddle the boundary.
EXPIRY_MARGIN = timedelta(minutes=5)


class PortalAuthError(RuntimeError):
    """The portal would not issue a session with the credentials given."""


def describe_error(response: httpx.Response) -> str:
    """Pull the human-readable reason out of a Supabase auth error.

    The status code alone does not distinguish a wrong password from an
    unconfirmed email or a disabled provider, and those need different things
    done about them.
    """
    try:
        payload = response.json()
    except ValueError:
        return response.text[:200].strip() or f"HTTP {response.status_code}"

    for key in ("error_description", "msg", "message", "error", "code"):
        value = payload.get(key)
        if value:
            return str(value)
    return f"HTTP {response.status_code}"


class SupabaseSession:
    """Holds an access token, refreshing it on demand.

    `on_token_rotated` is called with each new refresh token so the caller can
    persist it. Skipping that persistence means the session dies the next time
    the process restarts, because Supabase invalidates the token it just spent.
    """

    def __init__(
        self,
        api_url: str,
        anon_key: str,
        client: httpx.AsyncClient,
        refresh_token: str | None = None,
        email: str | None = None,
        password: str | None = None,
        on_token_rotated=None,
    ) -> None:
        self._api_url = api_url.rstrip("/")
        self._anon_key = anon_key
        self._refresh_token = refresh_token
        self._email = email
        self._password = password
        self._client = client
        self._on_token_rotated = on_token_rotated
        self._access_token: str | None = None
        self._expires_at = datetime.now(timezone.utc)

    @property
    def can_sign_in(self) -> bool:
        """Whether the session can rebuild itself without a browser."""
        return bool(self._email and self._password)

    async def access_token(self) -> str:
        if self._access_token and datetime.now(timezone.utc) < self._expires_at - EXPIRY_MARGIN:
            return self._access_token
        await self._refresh()
        return self._access_token  # type: ignore[return-value]

    async def headers(self) -> dict[str, str]:
        return {
            "apikey": self._anon_key,
            "Authorization": f"Bearer {await self.access_token()}",
        }

    async def _refresh(self) -> None:
        """Obtain a usable access token, by whichever route is available.

        A stored refresh token is tried first so an existing session is kept
        rather than piling up a new one on every restart. When that fails and a
        password is configured, the session rebuilds itself -- which is the
        difference between a bot that pauses until someone re-links it by hand
        and one that recovers on its own.
        """
        if self._refresh_token:
            try:
                await self._exchange_refresh_token()
                return
            except PortalAuthError:
                if not self.can_sign_in:
                    raise
                log.warning("Refresh token rejected; signing in with the password instead.")
        await self._sign_in()

    async def _exchange_refresh_token(self) -> None:
        response = await self._client.post(
            f"{self._api_url}/auth/v1/token",
            params={"grant_type": "refresh_token"},
            headers={"apikey": self._anon_key, "Content-Type": "application/json"},
            json={"refresh_token": self._refresh_token},
        )

        if response.status_code in (400, 401):
            raise PortalAuthError(
                "RecruitSage rejected the stored refresh token "
                f"({describe_error(response)}). Set PORTAL_EMAIL and PORTAL_PASSWORD "
                "in .env so the bot can sign itself back in, or run "
                "`python -m scripts.link_session` to capture a new token."
            )
        response.raise_for_status()
        self._adopt(response.json())

    async def _sign_in(self) -> None:
        """Start a fresh session with email and password."""
        if not self.can_sign_in:
            raise PortalAuthError(
                "No usable credentials. Set PORTAL_EMAIL and PORTAL_PASSWORD in .env, "
                "or run `python -m scripts.link_session`."
            )

        response = await self._client.post(
            f"{self._api_url}/auth/v1/token",
            params={"grant_type": "password"},
            headers={"apikey": self._anon_key, "Content-Type": "application/json"},
            json={"email": self._email, "password": self._password},
        )

        if response.status_code == 400:
            detail = describe_error(response)
            # Turnstile guards the login form. Only a person can clear it, so
            # password sign-in is simply unavailable here -- say so rather than
            # sending someone off to check a password that was never read.
            if "captcha" in detail.lower():
                raise PortalAuthError(
                    "RecruitSage requires a CAPTCHA to sign in, so the bot cannot use "
                    "a password. Sign in yourself and capture the session instead: "
                    "`python -m scripts.link_session`. Then clear PORTAL_PASSWORD "
                    "from .env."
                )
            raise PortalAuthError(
                f"RecruitSage rejected the password for {self._email} "
                f"({detail}). Run `python -m scripts.check_auth` to see the full "
                "response."
            )
        if response.status_code == 422:
            raise PortalAuthError(
                "RecruitSage has password sign-in disabled for this account "
                f"({describe_error(response)}). Use `python -m scripts.link_session` "
                "instead."
            )
        response.raise_for_status()
        self._adopt(response.json())
        log.info("Signed in to RecruitSage as %s", self._email)

    def _adopt(self, payload: dict) -> None:
        """Take up the session in `payload`, persisting the rotated token."""
        access_token = payload.get("access_token")
        rotated = payload.get("refresh_token")
        if not access_token or not rotated:
            raise PortalAuthError(
                "The portal returned no session. Its auth endpoint may have changed; "
                f"response keys were: {sorted(payload)}"
            )

        self._access_token = access_token
        self._expires_at = datetime.now(timezone.utc) + timedelta(
            seconds=int(payload.get("expires_in", 3600))
        )
        if rotated != self._refresh_token:
            self._refresh_token = rotated
            if self._on_token_rotated:
                self._on_token_rotated(rotated)
        log.debug("Portal session valid until %s", self._expires_at.isoformat())
