"""Tests for runtime-changeable settings.

A bad value here would quietly change when reminders fire, so validation runs
before anything is written and a rejected value must leave the running
configuration untouched.
"""

from datetime import time
from zoneinfo import ZoneInfo

import pytest

from bot.config import Config, ConfigError
from bot.scheduling import ActiveWindow
from bot.settings import TUNABLE_KEYS, Settings
from bot.store import Store


@pytest.fixture
def settings(tmp_path):
    store = Store(str(tmp_path / "settings.sqlite3"))
    config = Config(
        discord_token="t",
        guild_id=1,
        announce_channel_id=2,
        reminder_channel_id=2,
        batch_role_id=3,
        ping_everyone=False,
        owner_discord_id=4,
        portal_api_url="https://api.recruit.thapar.edu",
        portal_anon_key="anon",
        portal_refresh_token="refresh",
        portal_email="s@thapar.edu",
        portal_password="secret",
        target_batch="2027",
        timezone=ZoneInfo("Asia/Kolkata"),
        active_window=ActiveWindow(start=time(7, 0), end=time(1, 0)),
        nudge_offsets_hours=[48, 24, 6, 2],
        poll_interval_minutes=15,
    )
    yield Settings(config, store)
    store.close()


class TestDefaults:
    def test_falls_back_to_env_values(self, settings):
        assert settings.nudge_offsets_hours == [48, 24, 6, 2]
        assert settings.active_window == ActiveWindow(start=time(7, 0), end=time(1, 0))
        assert settings.poll_interval_minutes == 15
        assert settings.target_batch == "2027"

    def test_nothing_is_marked_customised_initially(self, settings):
        assert not any(settings.is_customised(key) for key in TUNABLE_KEYS)


class TestOverrides:
    def test_offsets_take_effect_and_are_sorted(self, settings):
        settings.set("nudge_offsets", "6,24,2")
        assert settings.nudge_offsets_hours == [24, 6, 2]
        assert settings.is_customised("nudge_offsets")

    def test_active_hours_take_effect(self, settings):
        settings.set("active_hours", "09:00-23:00")
        assert settings.active_window == ActiveWindow(start=time(9, 0), end=time(23, 0))

    def test_poll_interval_takes_effect(self, settings):
        settings.set("poll_interval", "30")
        assert settings.poll_interval_minutes == 30

    def test_target_batch_takes_effect(self, settings):
        settings.set("target_batch", "2028")
        assert settings.target_batch == "2028"

    def test_overrides_survive_a_restart(self, tmp_path):
        path = str(tmp_path / "persist.sqlite3")
        store = Store(path)
        config = Config(
            discord_token="t", guild_id=1, announce_channel_id=2, reminder_channel_id=2, batch_role_id=None, ping_everyone=True,
            owner_discord_id=4, portal_api_url="u", portal_anon_key="a",
            portal_refresh_token="r", portal_email="e", portal_password="p",
            target_batch="2027",
            timezone=ZoneInfo("UTC"),
            active_window=ActiveWindow(start=time(7, 0), end=time(1, 0)),
            nudge_offsets_hours=[48], poll_interval_minutes=15,
        )
        Settings(config, store).set("poll_interval", "45")
        store.close()

        reopened = Store(path)
        assert Settings(config, reopened).poll_interval_minutes == 45
        reopened.close()


class TestValidation:
    @pytest.mark.parametrize("bad", ["", "abc", "0", "-5", "24,zero"])
    def test_bad_offsets_are_rejected(self, settings, bad):
        with pytest.raises(ConfigError):
            settings.set("nudge_offsets", bad)

    @pytest.mark.parametrize("bad", ["07:00", "7pm-9pm", "07:00-07:00", "25:00-01:00"])
    def test_bad_active_hours_are_rejected(self, settings, bad):
        with pytest.raises(ConfigError):
            settings.set("active_hours", bad)

    @pytest.mark.parametrize("bad", ["0", "-1", "9999", "fifteen", "1.5"])
    def test_bad_poll_intervals_are_rejected(self, settings, bad):
        with pytest.raises(ConfigError):
            settings.set("poll_interval", bad)

    def test_unknown_setting_is_rejected(self, settings):
        with pytest.raises(ConfigError):
            settings.set("channel_id", "123")

    def test_a_rejected_value_does_not_change_anything(self, settings):
        settings.set("nudge_offsets", "24,6")
        with pytest.raises(ConfigError):
            settings.set("nudge_offsets", "not-a-number")
        assert settings.nudge_offsets_hours == [24, 6]


class TestReset:
    def test_reset_restores_the_env_value(self, settings):
        settings.set("poll_interval", "60")
        assert settings.poll_interval_minutes == 60

        settings.reset("poll_interval")
        assert settings.poll_interval_minutes == 15
        assert not settings.is_customised("poll_interval")

    def test_reset_is_safe_when_nothing_was_overridden(self, settings):
        settings.reset("target_batch")
        assert settings.target_batch == "2027"


class TestDisplay:
    def test_values_render_readably(self, settings):
        assert settings.display("nudge_offsets") == "48h, 24h, 6h, 2h"
        assert settings.display("active_hours") == "07:00-01:00"
        assert settings.display("poll_interval") == "15 min"
        assert settings.display("target_batch") == "2027"


class TestSecretReading:
    """Credentials must survive quoting, since a password containing '#'
    invites it and not every env loader strips the quotes."""

    @pytest.mark.parametrize(
        "raw,expected",
        [
            ('abc#123', 'abc#123'),
            ('"abc#123"', 'abc#123'),
            ("'abc#123'", 'abc#123'),
            ('  abc#123  ', 'abc#123'),
            ('"pa ss#1"', 'pa ss#1'),
            ('', ''),
            ('"', '"'),
            ('""', ''),
            ('"mismatched\'', '"mismatched\''),
        ],
    )
    def test_quotes_are_stripped_but_content_is_not(self, monkeypatch, raw, expected):
        from bot.config import _secret

        monkeypatch.setenv("SOME_SECRET", raw)
        assert _secret("SOME_SECRET") == expected

    def test_an_unset_secret_is_empty(self, monkeypatch):
        from bot.config import _secret

        monkeypatch.delenv("SOME_SECRET", raising=False)
        assert _secret("SOME_SECRET") == ""


class TestPingTarget:
    """BATCH_ROLE_ID resolves to either a role or a server-wide ping. Copying
    the server id is the obvious mistake, since that *is* the @everyone role."""

    def test_the_server_id_means_everyone(self, monkeypatch):
        from bot.config import _ping_target

        monkeypatch.setenv("BATCH_ROLE_ID", "999")
        assert _ping_target(999) == (None, True)

    @pytest.mark.parametrize("word", ["everyone", "@everyone", "EVERYONE", "all"])
    def test_the_word_everyone_is_accepted(self, monkeypatch, word):
        from bot.config import _ping_target

        monkeypatch.setenv("BATCH_ROLE_ID", word)
        assert _ping_target(999) == (None, True)

    def test_a_real_role_id_is_kept_as_a_role(self, monkeypatch):
        from bot.config import _ping_target

        monkeypatch.setenv("BATCH_ROLE_ID", "12345")
        assert _ping_target(999) == (12345, False)

    def test_unset_means_no_ping(self, monkeypatch):
        from bot.config import _ping_target

        monkeypatch.delenv("BATCH_ROLE_ID", raising=False)
        assert _ping_target(999) == (None, False)
