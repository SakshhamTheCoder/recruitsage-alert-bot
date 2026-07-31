"""Parsing tests for the portal rows.

The portal's exact column formats were read off its own JavaScript bundle, but
Postgres array columns surface through PostgREST in more than one shape, so the
parsing is deliberately tolerant and tested against each shape.
"""

from datetime import datetime, timezone

import pytest

from bot.portal.models import build_job, matches_batch, parse_timestamp


def job_row(**overrides):
    row = {
        "id": "abc-123",
        "title": "Software Engineer",
        "location": "Bengaluru",
        "job_type": "Full Time",
        "companies": {"name": "Acme"},
        "job_eligibilities": [{"eligible_batches": ["2027"], "eligible_years": None}],
        "job_availabilities": [{"application_deadline": "2026-08-12T17:00:00+00:00"}],
        "job_salaries": [{"ctc": "18 LPA"}],
    }
    row.update(overrides)
    return row


class TestParseTimestamp:
    @pytest.mark.parametrize(
        "raw",
        [
            "2026-08-12T17:00:00+00:00",
            "2026-08-12T17:00:00Z",
            "2026-08-12 17:00:00+00",
        ],
    )
    def test_accepts_postgrest_timestamp_shapes(self, raw):
        assert parse_timestamp(raw) == datetime(2026, 8, 12, 17, tzinfo=timezone.utc)

    def test_naive_timestamps_are_treated_as_utc(self):
        assert parse_timestamp("2026-08-12T17:00:00") == datetime(
            2026, 8, 12, 17, tzinfo=timezone.utc
        )

    @pytest.mark.parametrize("raw", [None, "", "not a date", 12345])
    def test_unparseable_values_yield_none(self, raw):
        assert parse_timestamp(raw) is None


class TestBuildJob:
    def test_reads_the_core_fields(self):
        job = build_job(job_row())
        assert job.company == "Acme"
        assert job.title == "Software Engineer"
        assert job.eligible_batches == ["2027"]
        assert job.deadline == datetime(2026, 8, 12, 17, tzinfo=timezone.utc)
        assert job.salary_note == "18 LPA"
        assert job.batch_unverified is False

    @pytest.mark.parametrize(
        "raw_batches",
        [
            ["2026", "2027"],       # JSON array
            "{2026,2027}",           # Postgres array literal
            '{"2026","2027"}',      # quoted Postgres array literal
            "2026, 2027",            # plain text
        ],
    )
    def test_batch_field_shapes_all_parse(self, raw_batches):
        job = build_job(job_row(job_eligibilities=[{"eligible_batches": raw_batches}]))
        assert job.eligible_batches == ["2026", "2027"]
        assert matches_batch(job, "2027") is True

    def test_earliest_deadline_wins_across_availabilities(self):
        job = build_job(
            job_row(
                job_availabilities=[
                    {"application_deadline": "2026-08-20T17:00:00Z"},
                    {"application_deadline": "2026-08-12T09:00:00Z"},
                    {"application_deadline": None},
                ]
            )
        )
        assert job.deadline == datetime(2026, 8, 12, 9, tzinfo=timezone.utc)

    def test_missing_relations_do_not_raise(self):
        job = build_job(
            {
                "id": "x",
                "title": None,
                "companies": None,
                "job_eligibilities": None,
                "job_availabilities": None,
                "job_salaries": None,
            }
        )
        assert job.company == "Unknown company"
        assert job.title == "Untitled role"
        assert job.deadline is None
        assert job.batch_unverified is True

    def test_duplicate_batches_are_collapsed(self):
        job = build_job(
            job_row(
                job_eligibilities=[
                    {"eligible_batches": ["2027"], "eligible_years": ["2027"]},
                    {"eligible_batches": ["2027"]},
                ]
            )
        )
        assert job.eligible_batches == ["2027"]


class TestMatchesBatch:
    def test_matching_batch_is_included(self):
        assert matches_batch(build_job(job_row()), "2027") is True

    def test_other_batches_are_excluded(self):
        job = build_job(job_row(job_eligibilities=[{"eligible_batches": ["2026"]}]))
        assert matches_batch(job, "2027") is False

    def test_batch_listed_under_eligible_years_still_matches(self):
        job = build_job(
            job_row(job_eligibilities=[{"eligible_batches": None, "eligible_years": [2027]}])
        )
        assert matches_batch(job, "2027") is True

    def test_postings_without_eligibility_data_are_kept(self):
        # Missing a real opening costs a placement; an extra alert costs a glance.
        job = build_job(job_row(job_eligibilities=[]))
        assert job.batch_unverified is True
        assert matches_batch(job, "2027") is True
