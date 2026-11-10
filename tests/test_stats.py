"""Pay parsing and the statistics built on it."""

from dataclasses import replace

from bot.portal.models import build_job
from bot.stats import render, summarize
from tests.test_portal_models import job_row
from tests.test_store import make_job


def job(**fields):
    return replace(make_job(), **fields)


class TestPayFigures:
    def test_flat_ctc_in_rupees_or_lakhs_reads_as_lakhs(self):
        rupees = build_job(job_row(job_salaries=[{"ctc": 1_800_000}]))
        lakhs = build_job(job_row(job_salaries=[{"ctc": 18}]))
        assert rupees.ctc_lpa == lakhs.ctc_lpa == 18

    def test_a_range_without_a_flat_ctc_uses_its_midpoint(self):
        built = build_job(job_row(job_salaries=[{"min_ctc": 10, "max_ctc": 20}]))
        assert built.ctc_lpa == 15

    def test_ctc_and_stipend_may_come_from_different_rows(self):
        built = build_job(job_row(job_salaries=[{"stipend": 40000}, {"ctc": 12}]))
        assert (built.ctc_lpa, built.stipend_monthly) == (12, 40000)

    def test_foreign_currency_and_text_figures_yield_nothing(self):
        built = build_job(job_row(job_salaries=[{"ctc": 50, "currency": "USD"}, {"ctc": "18 LPA"}]))
        assert built.ctc_lpa is None


class TestSummarize:
    def test_averages_skip_postings_with_no_figure(self):
        summary = summarize([job(ctc_lpa=10), job(ctc_lpa=20), job(ctc_lpa=None)])
        assert summary.postings == 3
        assert (summary.ctc_lpa.n, summary.ctc_lpa.mean) == (2, 15)
        assert summary.stipend_monthly is None

    def test_median_resists_an_outlier(self):
        summary = summarize([job(ctc_lpa=v) for v in (8, 9, 10, 100)])
        assert summary.ctc_lpa.median == 9.5

    def test_postings_without_eligibility_data_are_excluded(self):
        assert summarize([job(ctc_lpa=10, batch_unverified=True)]).postings == 0

    def test_cgpa_keeps_cutoffs_the_student_clears_and_unstated_ones(self):
        jobs = [
            job(ctc_lpa=10, cgpa_cutoff="7"),
            job(ctc_lpa=20, cgpa_cutoff="8.5"),
            job(ctc_lpa=30, cgpa_cutoff=None),
            job(ctc_lpa=40, cgpa_cutoff="not a number"),
        ]
        assert summarize(jobs, cgpa=7.5).ctc_lpa.n == 3


class TestRender:
    def test_states_scope_and_figures(self):
        text = render(summarize([job(ctc_lpa=12)]), "2027", cgpa=8)
        assert "batch 2027, CGPA 8" in text and "12.00 LPA" in text

    def test_empty_selection_says_so(self):
        assert "No postings match" in render(summarize([]), "2027")
