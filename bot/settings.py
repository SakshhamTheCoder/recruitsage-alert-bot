"""Settings that can be changed at runtime, without editing .env and restarting.

Values from the environment are the defaults. Anything changed through
`/config set` is persisted in the store and wins from then on, so a tweak
survives restarts without drifting out of sync with the file on disk.

Only the four tuning knobs live here. Discord IDs, portal credentials and the
database path stay in .env, because changing those from chat would mean the bot
could talk itself out of working.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from .config import Config, ConfigError, parse_clock, parse_offsets
from .scheduling import ActiveWindow
from .store import Store

SETTING_PREFIX = "setting:"


@dataclass(frozen=True)
class Tunable:
    key: str
    label: str
    help: str
    example: str


TUNABLES = (
    Tunable(
        "nudge_offsets",
        "Reminder offsets",
        "Hours before a deadline to send reminders.",
        "48,24,6,2",
    ),
    Tunable(
        "active_hours",
        "Active hours",
        "Reminders are only sent inside this window. It may wrap past midnight.",
        "07:00-01:00",
    ),
    Tunable(
        "poll_interval",
        "Poll interval",
        "Minutes between checks of the portal.",
        "15",
    ),
    Tunable(
        "target_batch",
        "Target batch",
        "Which graduating batch to watch for.",
        "2027",
    ),
)

TUNABLE_KEYS = tuple(item.key for item in TUNABLES)


class Settings:
    def __init__(self, config: Config, store: Store) -> None:
        self._config = config
        self._store = store

    def _override(self, key: str) -> str | None:
        return self._store.get_meta(f"{SETTING_PREFIX}{key}")

    @property
    def nudge_offsets_hours(self) -> list[float]:
        raw = self._override("nudge_offsets")
        return parse_offsets(raw) if raw else self._config.nudge_offsets_hours

    @property
    def active_window(self) -> ActiveWindow:
        raw = self._override("active_hours")
        if not raw:
            return self._config.active_window
        start, end = raw.split("-", 1)
        return ActiveWindow(start=parse_clock(start), end=parse_clock(end))

    @property
    def poll_interval_minutes(self) -> int:
        raw = self._override("poll_interval")
        return int(raw) if raw else self._config.poll_interval_minutes

    @property
    def target_batch(self) -> str:
        return self._override("target_batch") or self._config.target_batch

    def display(self, key: str) -> str:
        if key == "nudge_offsets":
            return ", ".join(f"{hours:g}h" for hours in self.nudge_offsets_hours)
        if key == "active_hours":
            window = self.active_window
            return f"{window.start:%H:%M}-{window.end:%H:%M}"
        if key == "poll_interval":
            return f"{self.poll_interval_minutes} min"
        return self.target_batch

    def is_customised(self, key: str) -> bool:
        return self._override(key) is not None

    def set(self, key: str, raw: str) -> str:
        """Validate and persist one setting. Returns how it now reads.

        Validation happens before writing, so a rejected value leaves the
        running configuration untouched rather than half-applied.
        """
        raw = raw.strip()
        if key not in TUNABLE_KEYS:
            raise ConfigError(f"Unknown setting {key!r}.")

        if key == "nudge_offsets":
            parse_offsets(raw)
        elif key == "active_hours":
            if "-" not in raw:
                raise ConfigError("Expected a range like 07:00-01:00.")
            start, end = raw.split("-", 1)
            if parse_clock(start) == parse_clock(end):
                raise ConfigError("Start and end cannot be the same time.")
        elif key == "poll_interval":
            if not raw.isdigit() or not 1 <= int(raw) <= 1440:
                raise ConfigError("Expected a whole number of minutes between 1 and 1440.")
        elif key == "target_batch":
            if not raw:
                raise ConfigError("Batch cannot be empty.")

        self._store.set_meta(f"{SETTING_PREFIX}{key}", raw)
        return self.display(key)

    def reset(self, key: str) -> str:
        """Drop an override so the .env value applies again."""
        if key not in TUNABLE_KEYS:
            raise ConfigError(f"Unknown setting {key!r}.")
        self._store.delete_meta(f"{SETTING_PREFIX}{key}")
        return self.display(key)


def on_poll_interval_changed(bot) -> Callable[[], None]:
    """Apply a new poll interval to the already-running loop."""

    def apply() -> None:
        bot.poll_loop.change_interval(minutes=bot.settings.poll_interval_minutes)

    return apply
