"""An announcement must not keep showing a deadline that has since moved.

The portal extends deadlines, and correcting the timezone in `parse_timestamp`
moved every stored deadline at once. In both cases the embed already sitting in
the channel states a time that is no longer true.

The clock is pinned so the run does not depend on whether the suite happens to
execute inside active hours.
"""

from datetime import datetime, time, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import discord
import pytest

from bot.config import Config
from bot.poller import AlertService
from bot.scheduling import ActiveWindow
from bot.settings import Settings
from bot.store import Store
from tests.test_store import make_job

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 8, 1, 10, 0, tzinfo=IST)
CHANNEL_ID = 2
MESSAGE_ID = 555


class FakePartialMessage:
    def __init__(self, message_id: int, channel: "FakeChannel"):
        self.id = message_id
        self._channel = channel

    async def edit(self, **fields):
        if self._channel.edit_error is not None:
            raise self._channel.edit_error
        self._channel.edits.append((self.id, fields))


class FakeChannel:
    """Enough of a text channel to see what the poller would have sent."""

    def __init__(self):
        self.sent: list[dict] = []
        self.edits: list[tuple[int, dict]] = []
        self.edit_error: Exception | None = None

    async def send(self, content=None, **fields):
        self.sent.append({"content": content, **fields})
        return SimpleNamespace(id=MESSAGE_ID)

    def get_partial_message(self, message_id: int) -> FakePartialMessage:
        return FakePartialMessage(message_id, self)


class FakePortal:
    def __init__(self):
        self.jobs: list = []

    async def fetch_jobs(self, target_batch):
        return list(self.jobs)


def http_error(status: int) -> discord.HTTPException:
    """A real discord.py error, so the poller's except clauses are exercised."""
    response = SimpleNamespace(status=status, reason="Not Found")
    kind = discord.NotFound if status == 404 else discord.HTTPException
    return kind(response, "gone")


@pytest.fixture
def alerts(tmp_path):
    store = Store(str(tmp_path / "poller.sqlite3"))
    config = Config(
        discord_token="t",
        guild_id=1,
        announce_channel_id=CHANNEL_ID,
        reminder_channel_id=CHANNEL_ID,
        batch_role_id=None,
        ping_everyone=False,
        owner_discord_id=4,
        portal_api_url="u",
        portal_anon_key="a",
        portal_refresh_token="r",
        portal_email="e",
        portal_password="p",
        target_batch="2027",
        timezone=IST,
        active_window=ActiveWindow(start=time(7, 0), end=time(1, 0)),
        nudge_offsets_hours=[48, 24, 6, 2],
        poll_interval_minutes=15,
    )
    channel = FakeChannel()
    portal = FakePortal()
    service = AlertService(
        bot=SimpleNamespace(get_channel=lambda channel_id: channel),
        config=config,
        settings=Settings(config, store),
        store=store,
        portal=portal,
    )
    service._now = lambda: NOW
    yield SimpleNamespace(service=service, store=store, channel=channel, portal=portal)
    store.close()


async def tick(alerts, jobs):
    """One full cycle: read the portal, then send whatever that produced."""
    alerts.portal.jobs = jobs
    await alerts.service.poll_portal()
    await alerts.service.dispatch_due()


async def announced(alerts, job):
    """Get one posting onto the board the way a normal run would."""
    await tick(alerts, [job])
    assert len(alerts.channel.sent) == 1, "the posting was never announced"
    return job


def moved(job, hours: float):
    return make_job(job.id, deadline=job.deadline + timedelta(hours=hours))


@pytest.mark.asyncio
class TestMovedDeadlines:
    async def test_the_announcement_is_re_rendered(self, alerts):
        job = await announced(alerts, make_job("a"))
        later = moved(job, 5.5)

        await tick(alerts, [later])

        assert len(alerts.channel.edits) == 1
        message_id, fields = alerts.channel.edits[0]
        assert message_id == MESSAGE_ID
        closes = fields["embed"].fields[0].value
        assert str(int(later.deadline.timestamp())) in closes
        assert str(int(job.deadline.timestamp())) not in closes

    async def test_an_unchanged_deadline_edits_nothing(self, alerts):
        job = await announced(alerts, make_job("a"))

        await tick(alerts, [job])

        assert alerts.channel.edits == []

    async def test_the_stored_deadline_moves_too(self, alerts):
        job = await announced(alerts, make_job("a"))
        earlier = moved(job, -5.5)

        await tick(alerts, [earlier])

        assert alerts.store.deadline_for("a") == earlier.deadline

    async def test_a_deleted_announcement_does_not_break_the_tick(self, alerts):
        job = await announced(alerts, make_job("a"))
        alerts.channel.edit_error = http_error(404)

        await tick(alerts, [moved(job, 5.5)])  # must not raise

        assert alerts.channel.edits == []

    async def test_a_failed_edit_is_dropped_rather_than_retried(self, alerts):
        """Discord refusing the edit is logged, not retried every minute
        forever. The stored deadline is already right, so reminders and the
        commands are unaffected -- only that one embed stays stale."""
        job = await announced(alerts, make_job("a"))
        alerts.channel.edit_error = http_error(500)

        await tick(alerts, [moved(job, 5.5)])
        alerts.channel.edit_error = None
        await alerts.service.dispatch_due()

        assert alerts.channel.edits == []
