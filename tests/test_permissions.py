"""Only the owner may change settings.

These settings decide when everyone in the server is reminded, so a gap here
would let any member silence the lot. The tests drive the registered command
callbacks rather than the guard helper alone, so a command that forgot to call
the guard would fail here.
"""

from datetime import time
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import discord
import pytest

from bot.config import Config
from bot.scheduling import ActiveWindow
from bot.settings import Settings
from bot.store import Store
from bot.ui.commands import register_commands

OWNER = 4
INTRUDER = 99


class FakeResponse:
    def __init__(self):
        self.replies: list[str] = []

    async def send_message(self, content=None, **kwargs):
        self.replies.append(content or "")


class FakeInteraction:
    def __init__(self, user_id: int):
        self.user = SimpleNamespace(id=user_id)
        self.response = FakeResponse()


class CapturingTree:
    """Stands in for CommandTree, keeping whatever gets registered."""

    def __init__(self):
        self.groups: list[discord.app_commands.Group] = []

    def command(self, **kwargs):
        def decorator(func):
            return func

        return decorator

    def add_command(self, command):
        self.groups.append(command)


@pytest.fixture
def bot(tmp_path):
    store = Store(str(tmp_path / "perm.sqlite3"))
    config = Config(
        discord_token="t",
        guild_id=1,
        announce_channel_id=2,
        reminder_channel_id=2,
        batch_role_id=None,
        ping_everyone=True,
        owner_discord_id=OWNER,
        portal_api_url="u",
        portal_anon_key="a",
        portal_refresh_token="r",
        portal_email="e",
        portal_password="p",
        target_batch="2027",
        timezone=ZoneInfo("Asia/Kolkata"),
        active_window=ActiveWindow(start=time(7, 0), end=time(1, 0)),
        nudge_offsets_hours=[48, 24, 6, 2],
        poll_interval_minutes=15,
    )
    fake = SimpleNamespace(
        tree=CapturingTree(),
        config=config,
        store=store,
        settings=Settings(config, store),
        service=None,
        poll_loop=SimpleNamespace(change_interval=lambda **kw: None),
    )
    register_commands(fake)
    yield fake
    store.close()


def config_command(bot, name: str):
    group = bot.tree.groups[0]
    command = group.get_command(name)
    assert command is not None, f"/config {name} was not registered"
    return command.callback


def offsets_choice():
    return discord.app_commands.Choice(name="Reminder offsets", value="nudge_offsets")


class TestConfigSet:
    @pytest.mark.asyncio
    async def test_the_owner_can_change_a_setting(self, bot):
        interaction = FakeInteraction(OWNER)
        await config_command(bot, "set")(interaction, offsets_choice(), "24,6")
        assert bot.settings.nudge_offsets_hours == [24, 6]

    @pytest.mark.asyncio
    async def test_anyone_else_is_refused(self, bot):
        interaction = FakeInteraction(INTRUDER)
        await config_command(bot, "set")(interaction, offsets_choice(), "1")
        assert "Only the bot owner" in interaction.response.replies[0]

    @pytest.mark.asyncio
    async def test_a_refused_change_does_not_take_effect(self, bot):
        await config_command(bot, "set")(FakeInteraction(INTRUDER), offsets_choice(), "1")
        assert bot.settings.nudge_offsets_hours == [48, 24, 6, 2]
        assert not bot.settings.is_customised("nudge_offsets")


class TestConfigReset:
    @pytest.mark.asyncio
    async def test_the_owner_can_reset(self, bot):
        bot.settings.set("nudge_offsets", "24,6")
        await config_command(bot, "reset")(FakeInteraction(OWNER), offsets_choice())
        assert bot.settings.nudge_offsets_hours == [48, 24, 6, 2]

    @pytest.mark.asyncio
    async def test_anyone_else_cannot_reset(self, bot):
        bot.settings.set("nudge_offsets", "24,6")
        interaction = FakeInteraction(INTRUDER)
        await config_command(bot, "reset")(interaction, offsets_choice())
        assert "Only the bot owner" in interaction.response.replies[0]
        assert bot.settings.nudge_offsets_hours == [24, 6]


class TestConfigShow:
    @pytest.mark.asyncio
    async def test_viewing_is_open_to_everyone(self, bot):
        interaction = FakeInteraction(INTRUDER)
        await config_command(bot, "show")(interaction)
        # Reading cannot change anything, and it is useful for knowing when a
        # reminder is due.
        assert "Only the bot owner" not in "".join(interaction.response.replies)


class TestGuardCoverage:
    def test_every_mutating_command_is_guarded(self, bot):
        """A command added later must not be able to skip the check."""
        import inspect

        group = bot.tree.groups[0]
        for command in group.commands:
            if command.name == "show":
                continue
            source = inspect.getsource(command.callback)
            assert "refuse_non_owner" in source, (
                f"/config {command.name} changes settings without an owner check"
            )
