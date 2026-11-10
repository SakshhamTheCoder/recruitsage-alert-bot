"""Shapes for the portal rows we care about, plus the parsing that gets there.

The portal returns whole rows; this module narrows them to the four questions
the bot actually asks: which company, what deadline, which batches, and have I
applied.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

# `application_deadline` arrives as a bare wall clock ("2026-08-01T23:00:00"),
# and the portal means campus time by it -- that row is the 11pm deadline its own
# page shows. Reading it as UTC put every deadline 5.5 hours late, which fired
# the "last chance" nudge after applications had already closed.
#
# This is the portal's own convention, not the viewer's, so it stays fixed here
# rather than following TIMEZONE -- that setting decides when *we* ping people.
PORTAL_TIMEZONE = ZoneInfo("Asia/Kolkata")


@dataclass(frozen=True)
class Job:
    id: str
    title: str
    company: str
    location: str | None
    job_type: str | None
    deadline: datetime | None
    eligible_batches: list[str]
    salary_note: str | None
    logo_url: str | None = None
    cgpa_cutoff: str | None = None
    allows_backlogs: bool | None = None
    selection_process: str | None = None
    jd_url: str | None = None
    apply_url: str | None = None
    # True when the posting carries no eligibility rows at all. We surface those
    # rather than dropping them, because a silent miss is the failure that
    # actually costs a placement.
    batch_unverified: bool = False
    # Numeric pay, for statistics. `salary_note` is for people; these are for
    # arithmetic. Both are None when the posting states no usable INR figure.
    ctc_lpa: float | None = None
    stipend_monthly: float | None = None

    @property
    def url(self) -> str:
        return f"https://recruit.thapar.edu/jobs/{self.id}"


def parse_timestamp(raw: Any) -> datetime | None:
    """Parse a PostgREST timestamp into an aware UTC datetime.

    A timestamp carrying no offset is read as `PORTAL_TIMEZONE`, because that is
    what the portal means by one.
    """
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip().replace(" ", "T")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    # Postgres writes two-digit UTC offsets ("+00"), which fromisoformat only
    # accepts from Python 3.11. Pad it so 3.10 parses the same values, because
    # a deadline that fails to parse silently becomes a job with no reminders.
    text = re.sub(r"([+-]\d{2})$", r"\1:00", text)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=PORTAL_TIMEZONE)
    return parsed.astimezone(timezone.utc)


def _batch_values(raw: Any) -> list[str]:
    """Normalise a batch field that may arrive as a list, a JSON-ish string, or null."""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        return [str(item).strip() for item in raw if str(item).strip()]
    text = str(raw).strip().strip("{}[]")
    if not text:
        return []
    return [part.strip().strip('"').strip("'") for part in text.split(",") if part.strip()]


def _earliest_deadline(availabilities: list[dict[str, Any]]) -> datetime | None:
    deadlines = [
        parsed
        for row in availabilities
        if (parsed := parse_timestamp(row.get("application_deadline")))
    ]
    return min(deadlines) if deadlines else None


def _rupees(value: Any) -> str | None:
    """Render a pay figure, guessing the unit from its magnitude.

    The portal stores these inconsistently -- some rows hold rupees, others
    already hold lakhs. A figure in the hundreds of thousands is plainly annual
    rupees; a small one is plainly already in lakhs. Anything else is passed
    through untouched rather than mangled into a confident wrong number.
    """
    if value in (None, "", 0):
        return None
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return str(value).strip() or None
    if amount >= 100_000:
        return f"{amount / 100_000:.2f}".rstrip("0").rstrip(".") + " LPA"
    if amount > 0:
        return f"{amount:g} LPA"
    return None


_INR = ("", "INR", "₹", "RS", "RUPEE", "RUPEES")


def _positive(value: Any) -> float | None:
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return None
    return amount if amount > 0 else None


def _to_lakhs(value: Any) -> float | None:
    """Numeric twin of `_rupees`: same magnitude rule, but a number or None."""
    amount = _positive(value)
    if amount is None:
        return None
    return amount / 100_000 if amount >= 100_000 else amount


def _pay_figures(salaries: list[dict[str, Any]]) -> tuple[float | None, float | None]:
    """(CTC in lakhs, monthly stipend), each taken from the first row stating it.

    A range with no flat CTC contributes its midpoint. Non-rupee rows are
    skipped, since lakh conversion would be wrong for them.
    """
    ctc: float | None = None
    stipend: float | None = None
    for row in salaries:
        if str(row.get("currency") or "").strip().upper() not in _INR:
            continue
        if ctc is None:
            low, high = _to_lakhs(row.get("min_ctc")), _to_lakhs(row.get("max_ctc"))
            ctc = _to_lakhs(row.get("ctc"))
            if ctc is None:
                ctc = (low + high) / 2 if low and high else low or high
        if stipend is None:
            stipend = _positive(row.get("stipend"))
    return ctc, stipend


def _stipend(value: Any) -> str | None:
    if value in (None, "", 0):
        return None
    try:
        return f"₹{float(value):,.0f}/month"
    except (TypeError, ValueError):
        return str(value).strip() or None


def _salary_note(salaries: list[dict[str, Any]]) -> str | None:
    """Every pay figure the posting states, one per line.

    Postings carry different combinations -- a range, a flat CTC, a gross
    figure, a stipend -- so each is shown when present rather than picking one
    and hiding the rest.
    """
    for row in salaries:
        # A non-rupee currency makes the lakh conversion wrong, so fall back to
        # printing the figure with its currency attached.
        currency = str(row.get("currency") or "").strip().upper()
        as_money = (
            _rupees
            if currency in _INR
            else lambda v: (f"{v:,} {currency}" if isinstance(v, (int, float)) else None)
        )

        lines: list[str] = []
        low, high = as_money(row.get("min_ctc")), as_money(row.get("max_ctc"))
        if low and high and low != high:
            lines.append(f"**CTC** {low} – {high}")
        elif (flat := as_money(row.get("ctc")) or low or high):
            lines.append(f"**CTC** {flat}")

        if gross := as_money(row.get("gross")):
            lines.append(f"**Gross** {gross}")
        if stipend := _stipend(row.get("stipend")):
            lines.append(f"**Stipend** {stipend}")
        if salary_type := str(row.get("salary_type") or "").strip():
            lines.append(salary_type)

        if lines:
            return "\n".join(lines)
    return None


def _eligibility_details(eligibilities: list[dict[str, Any]]) -> tuple[str | None, bool | None]:
    """The GPA cutoff, and whether backlogs are permitted.

    The cutoff lives in `min_gpa`; there is no cgpa column on this table.
    """
    cutoff: str | None = None
    backlogs: bool | None = None
    for row in eligibilities:
        if cutoff is None and row.get("min_gpa"):
            try:
                cutoff = f"{float(row['min_gpa']):g}"
            except (TypeError, ValueError):
                cutoff = str(row["min_gpa"]).strip() or None
        if backlogs is None:
            if row.get("disallow_backlog_ever"):
                backlogs = False
            elif row.get("allow_backlogs") is not None:
                backlogs = bool(row["allow_backlogs"])
    return cutoff, backlogs


def _jd_url(jd_files: list[dict[str, Any]]) -> str | None:
    """A direct link to the job description, when one is publicly reachable.

    Most rows hold a path into a private storage bucket, which can only be
    reached through a signed URL. Those expire, and a link button lives in a
    Discord message indefinitely, so embedding one would produce a button that
    works today and 404s next week. Only an absolute URL is linked; anything
    else is left to the posting page, which the other button already opens.
    """
    ordered = sorted(jd_files, key=lambda row: (row.get("ordinal") or 0))
    for row in ordered:
        if url := _https_url(row.get("file_path")):
            return url
    return None


def _https_url(value: Any) -> str | None:
    """Only pass through a usable image URL; Discord rejects anything else."""
    if not value or not isinstance(value, str):
        return None
    url = value.strip()
    return url if url.startswith(("http://", "https://")) else None


def build_job(row: dict[str, Any]) -> Job:
    eligibilities = row.get("job_eligibilities") or []
    availabilities = row.get("job_availabilities") or []
    salaries = row.get("job_salaries") or []
    jd_files = row.get("job_jd_files") or []
    company_row = row.get("companies") or {}
    company = company_row.get("name") or "Unknown company"
    cgpa_cutoff, allows_backlogs = _eligibility_details(eligibilities)
    ctc_lpa, stipend_monthly = _pay_figures(salaries)

    batches: list[str] = []
    for eligibility in eligibilities:
        batches.extend(_batch_values(eligibility.get("eligible_batches")))
        batches.extend(_batch_values(eligibility.get("eligible_years")))

    # Preserve order while removing duplicates, so the embed reads predictably.
    seen: set[str] = set()
    unique_batches = [b for b in batches if not (b in seen or seen.add(b))]

    return Job(
        id=str(row.get("id")),
        title=row.get("title") or "Untitled role",
        company=company,
        location=row.get("location"),
        job_type=row.get("job_type"),
        deadline=_earliest_deadline(availabilities),
        eligible_batches=unique_batches,
        salary_note=_salary_note(salaries),
        batch_unverified=not unique_batches,
        logo_url=_https_url(company_row.get("logo_url")),
        cgpa_cutoff=cgpa_cutoff,
        allows_backlogs=allows_backlogs,
        selection_process=(row.get("selection_process") or None),
        jd_url=_jd_url(jd_files),
        apply_url=_https_url(row.get("company_apply_url")),
        ctc_lpa=ctc_lpa,
        stipend_monthly=stipend_monthly,
    )


def is_open(job: Job, now: datetime | None = None) -> bool:
    """Whether a posting can still be applied to.

    Postings with no stated deadline count as open: the portal simply did not
    say, and dropping them would hide a live opening.
    """
    if job.deadline is None:
        return True
    return job.deadline > (now or datetime.now(timezone.utc))


def matches_batch(job: Job, target_batch: str) -> bool:
    """Whether a posting is open to the batch we care about.

    Postings with no eligibility data match too: we would rather review an
    irrelevant alert than miss a relevant one.
    """
    if job.batch_unverified:
        return True
    target = target_batch.strip()
    return any(target in value for value in job.eligible_batches)
