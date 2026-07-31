"""Tests for the state that decides whether an alert is sent at all."""

from datetime import datetime, timedelta, timezone

import pytest

from bot.portal.models import Job
from bot.store import Store

ALICE = 111
BOB = 222


@pytest.fixture
def store(tmp_path):
    store = Store(str(tmp_path / "test.sqlite3"))
    yield store
    store.close()


def make_job(job_id="job-1", deadline=None) -> Job:
    return Job(
        id=job_id,
        title="Software Engineer",
        company="Acme",
        location="Bengaluru",
        job_type="Full Time",
        deadline=deadline or datetime(2026, 8, 12, 17, tzinfo=timezone.utc),
        eligible_batches=["2027"],
        salary_note="18 LPA",
    )


class TestJobLifecycle:
    def test_new_job_is_pending_until_its_announce_time(self, store):
        now = datetime.now(timezone.utc)
        store.record_job(make_job(), announce_at=now + timedelta(hours=3))

        assert store.jobs_awaiting_announcement(now) == []
        assert store.jobs_awaiting_announcement(now + timedelta(hours=4)) == ["job-1"]

    def test_announced_job_is_not_announced_twice(self, store):
        now = datetime.now(timezone.utc)
        store.record_job(make_job(), announce_at=now)
        assert store.jobs_awaiting_announcement(now) == ["job-1"]

        store.mark_announced("job-1", message_id=999)
        assert store.jobs_awaiting_announcement(now) == []
        assert store.message_id_for("job-1") == 999
        assert store.announced_job_ids() == {"job-1"}

    def test_reseeing_a_job_updates_details_but_keeps_its_schedule(self, store):
        now = datetime.now(timezone.utc)
        store.record_job(make_job(), announce_at=now)
        store.mark_announced("job-1", message_id=1)

        moved = make_job(deadline=datetime(2026, 8, 20, 17, tzinfo=timezone.utc))
        store.record_job(moved, announce_at=now + timedelta(days=1))

        assert store.deadline_for("job-1") == moved.deadline
        # Still announced -- an updated deadline must not re-trigger the post.
        assert store.jobs_awaiting_announcement(now + timedelta(days=2)) == []

    def test_known_ids_tracks_discovery(self, store):
        assert store.known_job_ids() == set()
        store.record_job(make_job("a"), announce_at=datetime.now(timezone.utc))
        store.record_job(make_job("b"), announce_at=datetime.now(timezone.utc))
        assert store.known_job_ids() == {"a", "b"}


class TestAlertDeduplication:
    def test_each_reminder_fires_only_once(self, store):
        assert store.already_sent("job-1", "nudge:24h") is False
        store.mark_sent("job-1", "nudge:24h")
        assert store.already_sent("job-1", "nudge:24h") is True
        # A different offset is independent.
        assert store.already_sent("job-1", "nudge:6h") is False

    def test_marking_twice_is_harmless(self, store):
        store.mark_sent("job-1", "nudge:2h")
        store.mark_sent("job-1", "nudge:2h")
        assert store.already_sent("job-1", "nudge:2h") is True


class TestApplicationStatus:
    def test_applied_users_are_excluded_from_reminders(self, store):
        store.set_status(ALICE, "job-1", "applied", source="portal")
        assert store.users_settled_on("job-1") == {ALICE}
        assert store.status_for(ALICE, "job-1") == "applied"
        assert store.status_for(BOB, "job-1") is None

    def test_skipping_also_stops_reminders(self, store):
        store.set_status(BOB, "job-1", "skipped", source="button")
        assert store.users_settled_on("job-1") == {BOB}

    def test_status_is_per_job_not_global(self, store):
        store.set_status(ALICE, "job-1", "applied", source="button")
        assert store.users_settled_on("job-2") == set()

    def test_portal_confirmation_overrides_a_manual_skip(self, store):
        store.set_status(ALICE, "job-1", "skipped", source="button")
        store.set_status(ALICE, "job-1", "applied", source="portal")
        assert store.status_for(ALICE, "job-1") == "applied"
        assert store.applied_counts("job-1") == (1, 0)

    def test_clearing_puts_a_user_back_in_the_reminder_list(self, store):
        store.set_status(ALICE, "job-1", "applied", source="button")
        store.clear_status(ALICE, "job-1")
        assert store.status_for(ALICE, "job-1") is None
        assert store.users_settled_on("job-1") == set()

    def test_portal_sync_records_applications(self, store):
        store.sync_portal_applications(ALICE, {"job-1", "job-2"})
        assert store.users_settled_on("job-1") == {ALICE}
        assert store.status_for(ALICE, "job-2") == "applied"

    def test_withdrawing_on_the_portal_restores_reminders(self, store):
        store.sync_portal_applications(ALICE, {"job-1", "job-2"})
        store.sync_portal_applications(ALICE, {"job-1"})
        assert store.status_for(ALICE, "job-1") == "applied"
        assert store.status_for(ALICE, "job-2") is None

    def test_portal_sync_never_erases_a_button_press(self, store):
        store.set_status(ALICE, "job-9", "skipped", source="button")
        store.sync_portal_applications(ALICE, {"job-1"})
        assert store.status_for(ALICE, "job-9") == "skipped"

    def test_portal_sync_with_nothing_applied_clears_portal_rows_only(self, store):
        store.sync_portal_applications(ALICE, {"job-1"})
        store.set_status(ALICE, "job-2", "skipped", source="button")
        store.sync_portal_applications(ALICE, set())
        assert store.status_for(ALICE, "job-1") is None
        assert store.status_for(ALICE, "job-2") == "skipped"

    def test_portal_sync_leaves_other_users_alone(self, store):
        store.set_status(BOB, "job-1", "applied", source="button")
        store.sync_portal_applications(ALICE, set())
        assert store.status_for(BOB, "job-1") == "applied"

    def test_counts_split_applied_and_skipped(self, store):
        store.set_status(ALICE, "job-1", "applied", source="portal")
        store.set_status(BOB, "job-1", "skipped", source="button")
        assert store.applied_counts("job-1") == (1, 1)


class TestMeta:
    def test_rotated_refresh_token_survives_a_restart(self, tmp_path):
        path = str(tmp_path / "rotate.sqlite3")
        store = Store(path)
        store.set_meta("portal_refresh_token", "token-v1")
        store.set_meta("portal_refresh_token", "token-v2")
        store.close()

        reopened = Store(path)
        assert reopened.get_meta("portal_refresh_token") == "token-v2"
        reopened.close()

    def test_missing_key_is_none(self, store):
        assert store.get_meta("never-set") is None
