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
    """The stored refresh token no longer works and a browser login is needed."""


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
        refresh_token: str,
        client: httpx.AsyncClient,
        on_token_rotated=None,
    ) -> None:
        self._api_url = api_url.rstrip("/")
        self._anon_key = anon_key
        self._refresh_token = refresh_token
        self._client = client
        self._on_token_rotated = on_token_rotated
        self._access_token: str | None = None
        self._expires_at = datetime.now(timezone.utc)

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
        response = await self._client.post(
            f"{self._api_url}/auth/v1/token",
            params={"grant_type": "refresh_token"},
            headers={"apikey": self._anon_key, "Content-Type": "application/json"},
            json={"refresh_token": self._refresh_token},
        )

        if response.status_code in (400, 401):
            raise PortalAuthError(
                "RecruitSage rejected the stored refresh token. Sign in at "
                "https://recruit.thapar.edu and run `python -m scripts.link_session` "
                "again to capture a new one."
            )
        response.raise_for_status()

        payload = response.json()
        access_token = payload.get("access_token")
        rotated = payload.get("refresh_token")
        if not access_token or not rotated:
            raise PortalAuthError(
                "Token refresh returned no session. The portal's auth endpoint may "
                f"have changed; response keys were: {sorted(payload)}"
            )

        self._access_token = access_token
        self._expires_at = datetime.now(timezone.utc) + timedelta(
            seconds=int(payload.get("expires_in", 3600))
        )
        if rotated != self._refresh_token:
            self._refresh_token = rotated
            if self._on_token_rotated:
                self._on_token_rotated(rotated)
        log.info("Refreshed portal session, valid until %s", self._expires_at.isoformat())
