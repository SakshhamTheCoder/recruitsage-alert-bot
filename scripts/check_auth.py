"""Test the portal credentials in .env and print exactly what came back.

Restarting the bot to test a password is slow and buries the answer in the
journal. This tries the same request the bot makes and shows the raw response,
which is what distinguishes a wrong password from an unconfirmed email or a
provider that is switched off.

    python -m scripts.check_auth

Nothing is written; this only reads .env and asks the portal.
"""

from __future__ import annotations

import asyncio
import json

import httpx

from bot.config import Config, ConfigError
from bot.portal import browser_headers

# What Supabase's error codes actually mean for someone trying to fix this.
EXPLANATIONS = {
    "captcha_failed": (
        "The portal requires a CAPTCHA to sign in, which only a person can\n"
        "  complete. RecruitSage uses Cloudflare Turnstile on its login form, so\n"
        "  PORTAL_EMAIL and PORTAL_PASSWORD cannot be used by the bot at all.\n\n"
        "  This is not a problem with your password -- the request was refused\n"
        "  before your credentials were ever looked at.\n\n"
        "  Use the token route instead. You sign in yourself, CAPTCHA included,\n"
        "  and the bot reuses that session:\n"
        "      python -m scripts.link_session\n\n"
        "  Then clear PORTAL_PASSWORD from .env so the bot stops trying this."
    ),
    "invalid_credentials": (
        "The email and password pair is not accepted.\n"
        "  If you signed up through Google, the account may still have no password\n"
        "  set. Setting one usually means using the portal's 'forgot password' flow\n"
        "  and following the emailed link, not just filling in a profile field."
    ),
    "invalid_grant": (
        "The email and password pair is not accepted. Confirm you can sign in with\n"
        "  exactly these at https://recruit.thapar.edu in a private window."
    ),
    "email_not_confirmed": (
        "The address has not been confirmed for password sign-in. Check your inbox\n"
        "  for a confirmation link from the portal."
    ),
    "email_provider_disabled": (
        "The portal has email/password sign-in switched off entirely.\n"
        "  Use `python -m scripts.link_session` instead."
    ),
    "unsupported_grant_type": (
        "The portal does not accept password sign-in at all.\n"
        "  Use `python -m scripts.link_session` instead."
    ),
    "over_request_rate_limit": (
        "Too many attempts too quickly. Wait a few minutes before trying again."
    ),
}


async def check() -> int:
    try:
        config = Config.from_env()
    except ConfigError as exc:
        print(f"Configuration problem: {exc}")
        return 1

    if not (config.portal_email and config.portal_password):
        print("PORTAL_EMAIL and PORTAL_PASSWORD are not both set in .env.")
        return 1

    print(f"Email:    {config.portal_email}")
    print(f"Password: {len(config.portal_password)} characters", end="")
    # Length and edges catch stray quotes or spaces without showing the secret.
    print(f", starts {config.portal_password[0]!r}, ends {config.portal_password[-1]!r}")
    print(f"Endpoint: {config.portal_api_url}/auth/v1/token?grant_type=password\n")

    async with httpx.AsyncClient(timeout=30.0, headers=browser_headers()) as client:
        response = await client.post(
            f"{config.portal_api_url}/auth/v1/token",
            params={"grant_type": "password"},
            headers={"apikey": config.portal_anon_key, "Content-Type": "application/json"},
            json={"email": config.portal_email, "password": config.portal_password},
        )

    print(f"HTTP {response.status_code}")

    if response.status_code == 200:
        payload = response.json()
        user = payload.get("user") or {}
        print("\nSign-in succeeded.")
        print(f"  Signed in as: {user.get('email', config.portal_email)}")
        print(f"  Access token valid for {payload.get('expires_in', '?')} seconds")
        print("\nThe bot will work with these credentials. Restart it:")
        print("  sudo systemctl restart recruitsage-bot")
        return 0

    try:
        body = response.json()
        print(json.dumps(body, indent=2))
    except ValueError:
        print(response.text[:500])
        return 1

    code = str(body.get("error_code") or body.get("code") or body.get("error") or "")
    explanation = EXPLANATIONS.get(code)
    print()
    if explanation:
        print(f"What this means:\n  {explanation}")
    else:
        print("What this means:\n  Unrecognised error — the raw response above is the best clue.")
    return 1


def main() -> int:
    return asyncio.run(check())


if __name__ == "__main__":
    raise SystemExit(main())
