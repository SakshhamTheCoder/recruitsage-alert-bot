"""Configuration loaded from the environment, validated once at startup.

Failing here with a specific message is much cheaper than failing later inside
a poll loop with a KeyError.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv

from .scheduling import ActiveWindow

DEFAULT_API_URL = "https://api.recruit.thapar.edu"
DEFAULT_NUDGE_OFFSETS = "48,24,6,2"


class ConfigError(RuntimeError):
    """Raised when the environment is missing or malformed."""


def _secret(name: str) -> str:
    """Read a credential, tolerating quotes around it.

    python-dotenv strips surrounding quotes but Docker's env_file does not, so
    a password quoted to protect a '#' would arrive with the quotes attached
    under Docker and be rejected for no visible reason.
    """
    value = os.environ.get(name, "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(
            f"{name} is not set. Copy .env.example to .env and fill it in."
        )
    return value


def _required_int(name: str) -> int:
    raw = _required(name)
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(
            f"{name} must be a numeric Discord ID, got {raw!r}. "
            "Enable Developer Mode in Discord, then right-click and Copy ID."
        ) from exc


def _optional_int(name: str) -> int | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a numeric Discord ID, got {raw!r}.") from exc


def _ping_target(guild_id: int) -> tuple[int | None, bool]:
    """Resolve BATCH_ROLE_ID into (role id, ping everyone).

    Accepts the word "everyone", and also recognises the server id, since
    that is the id of the @everyone role and copying it is the obvious mistake
    to make when looking for a role to ping.
    """
    raw = os.environ.get("BATCH_ROLE_ID", "").strip()
    if not raw:
        return None, False
    if raw.casefold() in ("everyone", "@everyone", "all"):
        return None, True
    role_id = _optional_int("BATCH_ROLE_ID")
    if role_id == guild_id:
        return None, True
    return role_id, False


def parse_clock(raw: str) -> time:
    """Parse an HH:MM clock time. Shared by env loading and /config set."""
    try:
        hour, minute = (int(part) for part in raw.strip().split(":", 1))
        return time(hour, minute)
    except (ValueError, TypeError) as exc:
        raise ConfigError(f"Expected a time like 07:00, got {raw!r}.") from exc


def parse_offsets(raw: str) -> list[float]:
    """Parse a comma-separated list of hours-before-deadline, longest first."""
    try:
        offsets = [float(part) for part in raw.split(",") if part.strip()]
    except ValueError as exc:
        raise ConfigError(
            f"Expected a comma-separated list of hours like 48,24,6,2 — got {raw!r}."
        ) from exc
    if not offsets:
        raise ConfigError("At least one reminder offset is required.")
    if any(offset <= 0 for offset in offsets):
        raise ConfigError("Reminder offsets must be greater than zero.")
    return sorted(set(offsets), reverse=True)


def _parse_clock(name: str, default: str) -> time:
    try:
        return parse_clock(os.environ.get(name, default))
    except ConfigError as exc:
        raise ConfigError(f"{name}: {exc}") from exc


def _parse_offsets(raw: str) -> list[float]:
    try:
        return parse_offsets(raw)
    except ConfigError as exc:
        raise ConfigError(f"NUDGE_OFFSETS_HOURS: {exc}") from exc


@dataclass(frozen=True)
class Config:
    discord_token: str
    guild_id: int
    announce_channel_id: int
    # Where deadline reminders go. Defaults to the announce channel, so the
    # two can be split without anything else changing.
    reminder_channel_id: int
    batch_role_id: int | None
    # Set when alerts should ping the whole server. The server-wide role is
    # mentioned by name rather than by id, so it is tracked separately instead
    # of being smuggled through batch_role_id.
    ping_everyone: bool
    # Who to DM if the portal session dies, and the fallback ping target when
    # role membership is unavailable.
    owner_discord_id: int

    portal_api_url: str
    portal_anon_key: str
    # Either a refresh token, or an email/password pair the bot can sign in
    # with. The password route is preferred: it lets a dead session rebuild
    # itself instead of waiting for a human to paste a new token.
    portal_refresh_token: str
    portal_email: str
    portal_password: str

    target_batch: str
    timezone: ZoneInfo
    active_window: ActiveWindow
    nudge_offsets_hours: list[float] = field(default_factory=list)
    poll_interval_minutes: int = 15
    database_path: str = "data/alerts.sqlite3"

    @classmethod
    def from_env(cls) -> "Config":
        load_dotenv()

        timezone_name = os.environ.get("TIMEZONE", "Asia/Kolkata").strip()
        try:
            timezone = ZoneInfo(timezone_name)
        except ZoneInfoNotFoundError as exc:
            raise ConfigError(f"Unknown TIMEZONE {timezone_name!r}.") from exc

        poll_interval = int(os.environ.get("POLL_INTERVAL_MINUTES", "15"))
        if poll_interval < 1:
            raise ConfigError("POLL_INTERVAL_MINUTES must be at least 1.")

        refresh_token = os.environ.get("PORTAL_REFRESH_TOKEN", "").strip()
        has_password = bool(
            os.environ.get("PORTAL_EMAIL", "").strip()
            and os.environ.get("PORTAL_PASSWORD", "").strip()
        )
        if not refresh_token and not has_password:
            raise ConfigError(
                "No portal credentials. Set PORTAL_EMAIL and PORTAL_PASSWORD in .env "
                "(preferred — the bot can then recover on its own), or run "
                "`python -m scripts.link_session` to capture a refresh token."
            )

        guild_id = _required_int("DISCORD_GUILD_ID")
        announce_channel_id = _required_int("ANNOUNCE_CHANNEL_ID")
        batch_role_id, ping_everyone = _ping_target(guild_id)

        return cls(
            discord_token=_required("DISCORD_TOKEN"),
            guild_id=guild_id,
            announce_channel_id=announce_channel_id,
            reminder_channel_id=_optional_int("REMINDER_CHANNEL_ID") or announce_channel_id,
            batch_role_id=batch_role_id,
            ping_everyone=ping_everyone,
            owner_discord_id=_required_int("OWNER_DISCORD_ID"),
            portal_api_url=os.environ.get("PORTAL_API_URL", DEFAULT_API_URL).rstrip("/"),
            portal_anon_key=_secret("PORTAL_ANON_KEY") or _required("PORTAL_ANON_KEY"),
            portal_refresh_token=_secret("PORTAL_REFRESH_TOKEN"),
            portal_email=os.environ.get("PORTAL_EMAIL", "").strip().lower(),
            portal_password=_secret("PORTAL_PASSWORD"),
            target_batch=os.environ.get("TARGET_BATCH", "2027").strip(),
            timezone=timezone,
            active_window=ActiveWindow(
                start=_parse_clock("ACTIVE_HOURS_START", "07:00"),
                end=_parse_clock("ACTIVE_HOURS_END", "01:00"),
            ),
            nudge_offsets_hours=_parse_offsets(
                os.environ.get("NUDGE_OFFSETS_HOURS", DEFAULT_NUDGE_OFFSETS)
            ),
            poll_interval_minutes=poll_interval,
            database_path=os.environ.get("DATABASE_PATH", "data/alerts.sqlite3"),
        )
