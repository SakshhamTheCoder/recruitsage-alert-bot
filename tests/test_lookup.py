"""Tests for the search and bookkeeping the slash commands and unseed rely on."""

from datetime import datetime, timedelta, timezone

import pytest

from bot.store import Store
from tests.test_store import make_job

ALICE = 111
BOB = 222


@pytest.fixture
def store(tmp_path):
    store = Store(str(tmp_path / "lookup.sqlite3"))
    yield store
    store.close()


def seeded(store, job_id, title, company, hours_ahead=48):
    job = make_job(job_id)
    object.__setattr__(job, "title", title)
    object.__setattr__(job, "company", company)
    object.__setattr__(
        job, "deadline", datetime.now(timezone.utc) + timedelta(hours=hours_ahead)
    )
    store.record_job(job, announce_at=datetime.now(timezone.utc))
    store.mark_announced(job_id, message_id=None)
    return job


class TestSearchJobs:
    def test_matches_company_or_title_case_insensitively(self, store):
        seeded(store, "a", "Software Engineer", "Goldman Sachs")
        seeded(store, "b", "Data Analyst", "Acme")

        assert {r["id"] for r in store.search_jobs("goldman")} == {"a"}
        assert {r["id"] for r in store.search_jobs("analyst")} == {"b"}

    def test_empty_query_returns_everything(self, store):
        seeded(store, "a", "One", "Acme")
        seeded(store, "b", "Two", "Beta")
        assert len(store.search_jobs("")) == 2

    def test_results_are_ordered_by_deadline(self, store):
        seeded(store, "later", "Late", "Acme", hours_ahead=200)
        seeded(store, "sooner", "Soon", "Beta", hours_ahead=5)
        assert [r["id"] for r in store.search_jobs("")] == ["sooner", "later"]

    def test_no_match_returns_nothing(self, store):
        seeded(store, "a", "Software Engineer", "Acme")
        assert store.search_jobs("nonexistent") == []


class TestResetAnnouncement:
    def test_requeues_the_posting(self, store):
        seeded(store, "a", "Engineer", "Acme")
        assert store.announced_job_ids() == {"a"}

        now = datetime.now(timezone.utc)
        store.reset_announcement("a", announce_at=now)

        assert store.announced_job_ids() == set()
        assert store.jobs_awaiting_announcement(now + timedelta(minutes=1)) == ["a"]

    def test_clears_spent_reminders_so_it_behaves_like_a_new_posting(self, store):
        seeded(store, "a", "Engineer", "Acme")
        store.mark_sent("a", "nudge:24h")
        assert store.already_sent("a", "nudge:24h") is True

        store.reset_announcement("a", announce_at=datetime.now(timezone.utc))
        assert store.already_sent("a", "nudge:24h") is False

    def test_leaves_other_postings_alone(self, store):
        seeded(store, "a", "One", "Acme")
        seeded(store, "b", "Two", "Beta")
        store.mark_sent("b", "nudge:6h")

        store.reset_announcement("a", announce_at=datetime.now(timezone.utc))

        assert store.announced_job_ids() == {"b"}
        assert store.already_sent("b", "nudge:6h") is True


class TestUserTotals:
    def test_counts_across_all_postings(self, store):
        store.set_status(ALICE, "a", "applied")
        store.set_status(ALICE, "b", "applied")
        store.set_status(ALICE, "c", "skipped")
        assert store.user_totals(ALICE) == (2, 1)

    def test_totals_are_per_user(self, store):
        store.set_status(ALICE, "a", "applied")
        store.set_status(BOB, "a", "skipped")
        assert store.user_totals(ALICE) == (1, 0)
        assert store.user_totals(BOB) == (0, 1)

    def test_no_activity_is_zero(self, store):
        assert store.user_totals(ALICE) == (0, 0)

    def test_applied_list_excludes_skipped(self, store):
        store.set_status(ALICE, "a", "applied")
        store.set_status(ALICE, "b", "skipped")
        assert store.jobs_applied_by(ALICE) == {"a"}


class TestExpiryFiltering:
    def test_closed_postings_are_hidden_by_default(self, store):
        seeded(store, "live", "Open Role", "Acme", hours_ahead=48)
        seeded(store, "dead", "Closed Role", "Beta", hours_ahead=-48)
        assert {r["id"] for r in store.search_jobs("")} == {"live"}

    def test_closed_postings_are_available_on_request(self, store):
        seeded(store, "live", "Open Role", "Acme", hours_ahead=48)
        seeded(store, "dead", "Closed Role", "Beta", hours_ahead=-48)
        assert len(store.search_jobs("", include_expired=True)) == 2

    def test_postings_without_a_deadline_count_as_open(self, store):
        job = make_job("undated")
        object.__setattr__(job, "deadline", None)
        store.record_job(job, announce_at=datetime.now(timezone.utc))
        assert {r["id"] for r in store.search_jobs("")} == {"undated"}

    def test_filter_applies_to_text_search_too(self, store):
        seeded(store, "dead", "Analyst", "Goldman", hours_ahead=-1)
        assert store.search_jobs("goldman") == []
        assert len(store.search_jobs("goldman", include_expired=True)) == 1
