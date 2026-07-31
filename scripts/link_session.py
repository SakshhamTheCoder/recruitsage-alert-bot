"""Capture a RecruitSage refresh token from a browser session.

RecruitSage signs you in with Google, which a script cannot replay. But once
you are signed in, the browser holds a Supabase session containing a refresh
token, and that token can be exchanged for fresh access tokens indefinitely.
This script reads that session and writes the token into .env.

Run it once, then again only if the bot DMs you that the session expired.

    python -m scripts.link_session

You will be asked to paste a blob of JSON copied from your browser. Nothing is
sent anywhere: the token is verified against the portal and written locally.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path

import httpx

from bot.portal import browser_headers

PORTAL = "https://recruit.thapar.edu"
API_URL = "https://api.recruit.thapar.edu"
ENV_PATH = Path(__file__).resolve().parent.parent / ".env"

INSTRUCTIONS = f"""
Linking your RecruitSage session
================================

1. Open {PORTAL} in Chrome and sign in with your Thapar Google account.
2. Press F12 to open DevTools, then go to the "Application" tab.
3. In the left sidebar: Local Storage -> {PORTAL}
4. Find the key that starts with  sb-  and ends with  -auth-token
5. Click it, copy the whole value (it is JSON starting with a brace).
6. Paste it below and press Enter twice.

The value contains a login token. Keep it as private as your password.
"""


def read_pasted_session() -> dict:
    print("Paste the value here, then press Enter on a blank line:\n")
    lines: list[str] = []
    for line in sys.stdin:
        if not line.strip() and lines:
            break
        lines.append(line)
    raw = "".join(lines).strip()

    if not raw:
        raise SystemExit("Nothing pasted. Run the script again.")

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        raise SystemExit(
            "That did not parse as JSON. Copy the entire value of the "
            "sb-...-auth-token key, including the outer braces."
        )

    # Supabase has shipped a few shapes for this value over the years.
    if isinstance(payload, list) and payload:
        payload = payload[0]
    if isinstance(payload, dict) and "currentSession" in payload:
        payload = payload["currentSession"]
    if not isinstance(payload, dict):
        raise SystemExit("Unexpected session format — could not find a session object.")
    return payload


def extract(payload: dict) -> tuple[str, str]:
    refresh_token = payload.get("refresh_token")
    if not refresh_token:
        raise SystemExit(
            "No refresh_token in that value. Make sure you copied the "
            "sb-...-auth-token key and not a different one."
        )
    email = (payload.get("user") or {}).get("email", "")
    return refresh_token, email


async def verify(refresh_token: str, anon_key: str) -> str:
    """Spend the token once to prove it works, returning the rotated token.

    Supabase rotates refresh tokens on use, so the value we store must be the
    *new* one -- writing back the pasted token would store a spent credential.
    """
    async with httpx.AsyncClient(timeout=30.0, headers=browser_headers()) as client:
        response = await client.post(
            f"{API_URL}/auth/v1/token",
            params={"grant_type": "refresh_token"},
            headers={"apikey": anon_key, "Content-Type": "application/json"},
            json={"refresh_token": refresh_token},
        )
    if response.status_code >= 400:
        raise SystemExit(
            f"The portal rejected that token ({response.status_code}). "
            "Sign in again in the browser and re-copy the value.\n"
            f"{response.text[:300]}"
        )
    rotated = response.json().get("refresh_token")
    if not rotated:
        raise SystemExit("Refresh succeeded but returned no new token.")
    return rotated


def update_env(refresh_token: str, email: str) -> None:
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.exists() else []

    def upsert(key: str, value: str) -> None:
        pattern = re.compile(rf"^{re.escape(key)}=")
        for index, line in enumerate(lines):
            if pattern.match(line):
                lines[index] = f"{key}={value}"
                return
        lines.append(f"{key}={value}")

    upsert("PORTAL_REFRESH_TOKEN", refresh_token)
    if email:
        upsert("PORTAL_EMAIL", email)

    ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def read_anon_key() -> str:
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            if line.startswith("PORTAL_ANON_KEY="):
                key = line.split("=", 1)[1].strip()
                if key:
                    return key
    raise SystemExit(
        "PORTAL_ANON_KEY is not set in .env. Copy .env.example to .env first "
        "(the key is already filled in there)."
    )


def main() -> None:
    print(INSTRUCTIONS)
    anon_key = read_anon_key()
    payload = read_pasted_session()
    refresh_token, email = extract(payload)
    rotated = asyncio.run(verify(refresh_token, anon_key))
    update_env(rotated, email)

    print("\nSession linked and verified.")
    if email:
        print(f"Signed in as: {email}")
    print(f"Token written to: {ENV_PATH}")
    print("\nIMPORTANT: log out of RecruitSage in the browser only if you must —")
    print("logging out invalidates this token and you would need to link again.")


if __name__ == "__main__":
    main()
