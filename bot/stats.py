"""Pay and eligibility statistics over the postings the poller already holds.

Pure functions only: nothing here touches the portal, so `/stats` costs no
request. Postings state the pay on offer, not what anyone was hired at, and the
rendered message says so.
"""

from __future__ import annotations

from dataclasses import dataclass
from statistics import mean, median

from .portal.models import Job


@dataclass(frozen=True)
class Spread:
    n: int
    mean: float
    median: float


@dataclass(frozen=True)
class Summary:
    postings: int
    ctc_lpa: Spread | None
    stipend_monthly: Spread | None


def _spread(values: list[float]) -> Spread | None:
    return Spread(len(values), mean(values), median(values)) if values else None


def _cutoff(job: Job) -> float | None:
    try:
        return float(job.cgpa_cutoff) if job.cgpa_cutoff else None
    except ValueError:
        return None


def summarize(jobs: list[Job], cgpa: float | None = None) -> Summary:
    """Statistics over `jobs`, which the caller has already narrowed to one batch.

    Postings with no eligibility data are dropped: the poller keeps them so an
    alert is never missed, but they cannot be said to belong to the batch.
    With `cgpa`, only postings that student would clear are kept; one with no
    stated cutoff is kept too, since nothing excludes them.
    """
    chosen = [
        job
        for job in jobs
        if not job.batch_unverified
        and (cgpa is None or (cutoff := _cutoff(job)) is None or cutoff <= cgpa)
    ]
    return Summary(
        postings=len(chosen),
        ctc_lpa=_spread([j.ctc_lpa for j in chosen if j.ctc_lpa is not None]),
        stipend_monthly=_spread(
            [j.stipend_monthly for j in chosen if j.stipend_monthly is not None]
        ),
    )


def render(summary: Summary, batch: str, cgpa: float | None = None) -> str:
    scope = f"batch {batch}" + (f", CGPA {cgpa:g}" if cgpa is not None else "")
    if not summary.postings:
        return f"**Placement stats — {scope}**\nNo postings match."

    def line(label: str, spread: Spread | None, fmt) -> str:
        if spread is None:
            return f"**{label}** — no figures posted"
        return (
            f"**{label}** — avg {fmt(spread.mean)} · median {fmt(spread.median)} "
            f"· {spread.n} posting(s)"
        )

    return "\n".join(
        [
            f"**Placement stats — {scope}** · {summary.postings} posting(s)",
            line("CTC", summary.ctc_lpa, lambda v: f"{v:.2f} LPA"),
            line("Stipend", summary.stipend_monthly, lambda v: f"₹{v:,.0f}/month"),
            "-# Pay on offer in postings, not final placements. Postings without a "
            "figure are left out of each average.",
        ]
    )
