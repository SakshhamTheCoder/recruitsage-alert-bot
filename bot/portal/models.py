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
    # True when the posting carries no eligibility rows at all. We surface those
    # rather than dropping them, because a silent miss is the failure that
    # actually costs a placement.
    batch_unverified: bool = False

    @property
    def url(self) -> str:
        return f"https://recruit.thapar.edu/jobs/{self.id}"


def parse_timestamp(raw: Any) -> datetime | None:
    """Parse a PostgREST timestamp into an aware UTC datetime."""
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
        parsed = parsed.replace(tzinfo=timezone.utc)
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


def _salary_note(salaries: list[dict[str, Any]]) -> str | None:
    """Best-effort human summary of the salary rows, which vary by posting."""
    for row in salaries:
        for key in ("ctc", "total_ctc", "package", "gross_salary", "amount"):
            value = row.get(key)
            if value:
                return f"{value}"
    return None


def build_job(row: dict[str, Any]) -> Job:
    eligibilities = row.get("job_eligibilities") or []
    availabilities = row.get("job_availabilities") or []
    salaries = row.get("job_salaries") or []
    company = (row.get("companies") or {}).get("name") or "Unknown company"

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
