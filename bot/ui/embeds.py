"""Rendering job postings into Discord messages.

Discord's `<t:unix:R>` timestamps render in each viewer's own locale and count
down on their own, which beats writing "closes in 6 hours" into static text
that goes stale the moment it is posted.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import discord

from ..portal.models import Job

NEUTRAL = discord.Colour(0x4E5D78)
URGENT = discord.Colour(0xC0392B)
CLOSING_SOON = timedelta(hours=6)


def _timestamp(moment: datetime, style: str) -> str:
    return f"<t:{int(moment.timestamp())}:{style}>"


def job_embed(job: Job, applied: int = 0, skipped: int = 0) -> discord.Embed:
    closing_soon = (
        job.deadline is not None
        and job.deadline - datetime.now(timezone.utc) <= CLOSING_SOON
    )

    embed = discord.Embed(
        title=job.title,
        url=job.url,
        colour=URGENT if closing_soon else NEUTRAL,
    )
    embed.set_author(name=job.company)

    if job.deadline:
        embed.add_field(
            name="Deadline",
            value=f"{_timestamp(job.deadline, 'f')} ({_timestamp(job.deadline, 'R')})",
            inline=False,
        )
    else:
        embed.add_field(
            name="Deadline",
            value="Not listed on the portal — check the posting.",
            inline=False,
        )

    if job.location:
        embed.add_field(name="Location", value=job.location, inline=True)
    if job.job_type:
        embed.add_field(name="Type", value=job.job_type, inline=True)
    if job.salary_note:
        embed.add_field(name="Package", value=job.salary_note, inline=True)

    if job.batch_unverified:
        embed.add_field(
            name="Batch",
            value="Not stated on the posting — shown just in case. Verify before applying.",
            inline=False,
        )
    elif job.eligible_batches:
        embed.add_field(
            name="Batches", value=", ".join(job.eligible_batches), inline=False
        )

    embed.set_footer(text=footer_text(applied, skipped))
    return embed


def footer_text(applied: int, skipped: int) -> str:
    """The applied/skipped tally, kept here so the button handler and the
    initial render cannot drift apart."""
    if not applied and not skipped:
        return "Mark applied and this posting stops pinging you."
    parts = []
    if applied:
        parts.append(f"{applied} applied")
    if skipped:
        parts.append(f"{skipped} skipped")
    return " · ".join(parts)


def nudge_text(job: Job, mentions: list[str]) -> str:
    """The reminder that accompanies a re-ping of an existing posting."""
    who = " ".join(mentions)
    if job.deadline:
        when = f"closes {_timestamp(job.deadline, 'R')} ({_timestamp(job.deadline, 't')})"
    else:
        when = "is closing soon"
    return f"{who}\n**{job.company} — {job.title}** {when}."
