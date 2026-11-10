"""What a tick actually sends, when a deadline is not where it used to be.

The portal extends deadlines, and correcting the timezone in `parse_timestamp`
moved every stored deadline at once. That leaves two problems: an announcement
still stating the old time, and a pile of reminder slots that the new deadline
skipped straight past.

The clock is pinned so a run does not depend on whether the suite happens to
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

    async def fetch_batch(self, target_batch):
        return list(self.jobs)


def http_error(status: int) -> discord.HTTPException:
    """A real discord.py error, so the poller's except clauses are exercised."""
    response = SimpleNamespace(status=status, reason="Not Found")
    kind = discord.NotFound if status == 404 else discord.HTTPException
    return kind(response, "gone")


def build(tmp_path, window: ActiveWindow, now: datetime):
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
        active_window=window,
        nudge_offsets_hours=[48, 24, 6, 2],
        poll_interval_minutes=15,
    )
    channel = FakeChannel()
    portal = FakePortal()
    settings = Settings(config, store)
    service = AlertService(
        # No guild: reminders fall back to mentioning the owner, which is enough
        # for a recipient list to be non-empty.
        bot=SimpleNamespace(
            get_channel=lambda channel_id: channel, get_guild=lambda guild_id: None
        ),
        config=config,
        settings=settings,
        store=store,
        portal=portal,
    )
    harness = SimpleNamespace(
        service=service,
        store=store,
        channel=channel,
        portal=portal,
        settings=settings,
        now=now,
    )
    # The clock is read through the harness so a test can move it forward.
    service._now = lambda: harness.now
    return harness


@pytest.fixture
def alerts(tmp_path):
    harness = build(tmp_path, ActiveWindow(start=time(7, 0), end=time(1, 0)), NOW)
    yield harness
    harness.store.close()


@pytest.fixture
def always_active(tmp_path):
    """A service whose active hours never interfere.

    Clamping reminders into the window is `scheduling.py`'s job and is tested
    there; these tests are about which of several due reminders gets sent.
    """
    harness = build(
        tmp_path,
        ActiveWindow(start=time(0, 0), end=time(23, 59)),
        datetime.now(IST).replace(microsecond=0),
    )
    yield harness
    harness.store.close()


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


@pytest.mark.asyncio
class TestReminders:
    async def test_only_the_most_urgent_reminder_is_sent(self, always_active):
        """A deadline moving earlier leaves several reminder slots behind us at
        once. They all say the same thing, so one goes out and the rest retire."""
        alerts = always_active
        alerts.settings.set("nudge_offsets", "3, 1")
        start = alerts.now
        job = await announced(alerts, make_job("a", deadline=start + timedelta(hours=4)))

        alerts.now = start + timedelta(hours=3, minutes=30)
        await alerts.service.dispatch_due()

        reminders = [
            message for message in alerts.channel.sent if "closes" in message["content"]
        ]
        assert len(reminders) == 1
        assert "Last chance" in reminders[0]["content"]
        # The overtaken slot is retired rather than left to fire a minute later.
        assert alerts.store.already_sent(job.id, "nudge:3h")
        assert alerts.store.already_sent(job.id, "nudge:1h")

    async def test_a_reminder_still_goes_out_on_a_normal_schedule(self, always_active):
        alerts = always_active
        alerts.settings.set("nudge_offsets", "3, 1")
        start = alerts.now
        job = await announced(alerts, make_job("a", deadline=start + timedelta(hours=4)))

        alerts.now = start + timedelta(hours=1, minutes=30)  # past the 3h slot only
        await alerts.service.dispatch_due()
        assert alerts.store.already_sent(job.id, "nudge:3h")
        assert not alerts.store.already_sent(job.id, "nudge:1h")

        alerts.now = start + timedelta(hours=3, minutes=30)  # now past the 1h slot
        await alerts.service.dispatch_due()
        assert alerts.store.already_sent(job.id, "nudge:1h")
        assert len([m for m in alerts.channel.sent if "closes" in m["content"]]) == 2
