"""Parsing tests for the portal rows.

The portal's exact column formats were read off its own JavaScript bundle, but
Postgres array columns surface through PostgREST in more than one shape, so the
parsing is deliberately tolerant and tested against each shape.
"""

from datetime import datetime, timezone

import pytest

from bot.portal.models import PORTAL_TIMEZONE as IST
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

    def test_naive_timestamps_are_read_as_campus_time(self):
        assert parse_timestamp("2026-08-12T17:00:00") == datetime(
            2026, 8, 12, 11, 30, tzinfo=timezone.utc
        )

    def test_a_bare_deadline_keeps_the_hour_the_portal_shows(self):
        """The portal listed this one as "1 Aug, 11:00 pm"; it must not become
        4:30 am the next day, which is what reading it as UTC produced."""
        deadline = parse_timestamp("2026-08-01T23:00:00")
        assert deadline.astimezone(IST) == datetime(2026, 8, 1, 23, tzinfo=IST)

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
        assert job.salary_note == "**CTC** 18 LPA"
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


class TestPayFormatting:
    """The portal stores pay inconsistently, so the guess must degrade to the
    raw value rather than confidently print a wrong number."""

    def test_rupee_amounts_become_lakhs(self):
        job = build_job(job_row(job_salaries=[{"ctc": 1800000}]))
        assert job.salary_note == "**CTC** 18 LPA"

    def test_values_already_in_lakhs_are_left_alone(self):
        job = build_job(job_row(job_salaries=[{"ctc": 18}]))
        assert job.salary_note == "**CTC** 18 LPA"

    def test_a_range_is_shown_as_a_range(self):
        job = build_job(job_row(job_salaries=[{"min_ctc": 1200000, "max_ctc": 1800000}]))
        assert job.salary_note == "**CTC** 12 LPA – 18 LPA"

    def test_identical_bounds_collapse_to_one_figure(self):
        job = build_job(job_row(job_salaries=[{"min_ctc": 1800000, "max_ctc": 1800000}]))
        assert job.salary_note == "**CTC** 18 LPA"

    def test_stipends_are_shown_per_month(self):
        job = build_job(job_row(job_salaries=[{"stipend": 50000}]))
        assert job.salary_note == "**Stipend** ₹50,000/month"

    def test_free_text_passes_through(self):
        job = build_job(job_row(job_salaries=[{"ctc": "As per industry standards"}]))
        assert job.salary_note == "**CTC** As per industry standards"

    def test_no_salary_rows_yields_nothing(self):
        assert build_job(job_row(job_salaries=[])).salary_note is None

    def test_zero_is_not_reported_as_pay(self):
        assert build_job(job_row(job_salaries=[{"ctc": 0}])).salary_note is None


class TestEligibilityDetails:
    def test_cgpa_cutoff_is_read(self):
        job = build_job(job_row(job_eligibilities=[{"eligible_batches": ["2027"], "min_gpa": 6.5}]))
        assert job.cgpa_cutoff == "6.5"

    def test_whole_cgpa_loses_the_trailing_zero(self):
        job = build_job(job_row(job_eligibilities=[{"eligible_batches": ["2027"], "min_gpa": 7.0}]))
        assert job.cgpa_cutoff == "7"

    def test_a_permanent_backlog_ban_wins(self):
        job = build_job(
            job_row(job_eligibilities=[{"eligible_batches": ["2027"], "disallow_backlog_ever": True}])
        )
        assert job.allows_backlogs is False

    def test_allowed_backlogs_are_recorded(self):
        job = build_job(
            job_row(job_eligibilities=[{"eligible_batches": ["2027"], "allow_backlogs": True}])
        )
        assert job.allows_backlogs is True

    def test_unstated_rules_stay_unknown(self):
        job = build_job(job_row())
        assert job.cgpa_cutoff is None
        assert job.allows_backlogs is None


class TestLogoUrl:
    def test_an_https_logo_is_kept(self):
        job = build_job(job_row(companies={"name": "Acme", "logo_url": "https://cdn/x.png"}))
        assert job.logo_url == "https://cdn/x.png"

    @pytest.mark.parametrize("bad", [None, "", "not-a-url", "/relative/path.png", 42])
    def test_anything_discord_cannot_load_is_dropped(self, bad):
        job = build_job(job_row(companies={"name": "Acme", "logo_url": bad}))
        assert job.logo_url is None


class TestExtraSalaryFields:
    def test_gross_and_stipend_appear_alongside_ctc(self):
        job = build_job(
            job_row(job_salaries=[{"ctc": 1800000, "gross": 2000000, "stipend": 50000}])
        )
        assert job.salary_note == (
            "**CTC** 18 LPA\n**Gross** 20 LPA\n**Stipend** ₹50,000/month"
        )

    def test_salary_type_is_appended_as_context(self):
        job = build_job(job_row(job_salaries=[{"ctc": 1800000, "salary_type": "Fixed"}]))
        assert job.salary_note.endswith("Fixed")

    def test_a_foreign_currency_is_not_converted_to_lakhs(self):
        job = build_job(job_row(job_salaries=[{"ctc": 90000, "currency": "USD"}]))
        assert "LPA" not in job.salary_note
        assert "USD" in job.salary_note


class TestJdFiles:
    def test_a_full_url_becomes_the_jd_link(self):
        job = build_job(job_row(job_jd_files=[{"file_path": "https://cdn/jd.pdf", "ordinal": 1}]))
        assert job.jd_url == "https://cdn/jd.pdf"

    def test_the_lowest_ordinal_wins(self):
        job = build_job(
            job_row(
                job_jd_files=[
                    {"file_path": "https://cdn/second.pdf", "ordinal": 2},
                    {"file_path": "https://cdn/first.pdf", "ordinal": 1},
                ]
            )
        )
        assert job.jd_url == "https://cdn/first.pdf"

    def test_a_storage_relative_path_is_not_guessed_into_a_link(self):
        job = build_job(job_row(job_jd_files=[{"file_path": "jd/abc.pdf", "ordinal": 1}]))
        assert job.jd_url is None

    def test_no_jd_files_is_fine(self):
        assert build_job(job_row()).jd_url is None


class TestApplyUrl:
    def test_an_absolute_company_link_is_kept(self):
        job = build_job(job_row(company_apply_url="https://careers.acme.com/123"))
        assert job.apply_url == "https://careers.acme.com/123"

    @pytest.mark.parametrize("bad", [None, "", "careers.acme.com", "  "])
    def test_anything_unlinkable_is_dropped(self, bad):
        assert build_job(job_row(company_apply_url=bad)).apply_url is None
