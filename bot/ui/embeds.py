"""Rendering job postings into Discord messages.

The layout answers, in order, the questions someone actually has when a posting
appears: who is it, when does it close, can I apply, and is it worth it.
Everything else is secondary and sits below.

Discord's `<t:unix:R>` timestamps render in each viewer's own locale and count
down on their own, which beats writing "closes in 6 hours" into static text
that goes stale the moment it is posted.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import discord

from ..portal.models import Job

NEUTRAL = discord.Colour(0x4E5D78)
CLOSING = discord.Colour(0xB7791F)
URGENT = discord.Colour(0xC0392B)

CLOSING_SOON = timedelta(hours=24)
URGENT_WITHIN = timedelta(hours=6)

MAX_PROCESS_LENGTH = 180


def _timestamp(moment: datetime, style: str) -> str:
    return f"<t:{int(moment.timestamp())}:{style}>"


def _urgency(deadline: datetime | None) -> discord.Colour:
    """Colour tracks time left, reinforcing the countdown rather than replacing
    it -- the relative timestamp always states it in words too."""
    if deadline is None:
        return NEUTRAL
    remaining = deadline - datetime.now(timezone.utc)
    if remaining <= URGENT_WITHIN:
        return URGENT
    if remaining <= CLOSING_SOON:
        return CLOSING
    return NEUTRAL


def _eligibility_line(job: Job) -> str | None:
    """CGPA cutoff, plus backlogs only when they are allowed.

    Nearly every posting disallows backlogs, so stating it each time is noise
    that crowds out the cutoff. Permitting them is the exception, and that is
    worth saying.
    """
    parts = []
    if job.cgpa_cutoff:
        parts.append(f"CGPA {job.cgpa_cutoff}+")
    if job.allows_backlogs is True:
        parts.append("backlogs allowed")
    return " · ".join(parts) if parts else None


def _shorten(text: str, limit: int) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 1].rsplit(" ", 1)[0] + "…"


def job_embed(job: Job, applied: int = 0, skipped: int = 0) -> discord.Embed:
    embed = discord.Embed(
        title=_shorten(job.title, 240),
        url=job.url,
        colour=_urgency(job.deadline),
    )
    embed.set_author(name=_shorten(job.company, 240))

    # Recognisable at a glance when several postings are stacked in a channel.
    if job.logo_url:
        embed.set_thumbnail(url=job.logo_url)

    if job.deadline:
        embed.add_field(
            name="Closes",
            value=f"{_timestamp(job.deadline, 'R')}\n{_timestamp(job.deadline, 'f')}",
            inline=False,
        )
    else:
        embed.add_field(
            name="Closes",
            value="Not stated on the portal — check the posting.",
            inline=False,
        )

    # Pay can run to several lines now, so it gets its own row rather than
    # being squeezed into a third of the width.
    if job.salary_note:
        embed.add_field(name="Package", value=job.salary_note, inline=False)

    if eligibility := _eligibility_line(job):
        embed.add_field(name="Eligibility", value=eligibility, inline=True)
    if job.job_type:
        embed.add_field(name="Type", value=_shorten(job.job_type, 60), inline=True)
    if job.location:
        embed.add_field(name="Location", value=_shorten(job.location, 60), inline=True)

    if job.batch_unverified:
        embed.add_field(
            name="Batch",
            value="Not stated — shown just in case. Verify before applying.",
            inline=True,
        )
    elif job.eligible_batches:
        embed.add_field(
            name="Batches", value=", ".join(job.eligible_batches), inline=True
        )

    if job.selection_process:
        embed.add_field(
            name="Process",
            value=_shorten(job.selection_process, MAX_PROCESS_LENGTH),
            inline=False,
        )

    embed.set_footer(text=footer_text(applied, skipped))
    return embed


def footer_text(applied: int, skipped: int) -> str:
    """The applied/skipped tally, kept here so the button handler and the
    initial render cannot drift apart."""
    if not applied and not skipped:
        return "Mark applied and this posting stops reminding you"
    parts = []
    if applied:
        parts.append(f"{applied} applied")
    if skipped:
        parts.append(f"{skipped} skipped")
    return " · ".join(parts)


def nudge_text(
    job: Job, mentions: list[str], announcement_url: str | None = None
) -> str:
    """The reminder that accompanies a re-ping of an existing posting.

    `announcement_url` is supplied when reminders live in a different channel
    from announcements, where a reply cannot reach across.
    """
    who = " ".join(mentions)
    if job.deadline:
        remaining = job.deadline - datetime.now(timezone.utc)
        urgency = "**Last chance**" if remaining <= URGENT_WITHIN else "Reminder"
        when = f"closes {_timestamp(job.deadline, 'R')}"
    else:
        urgency = "Reminder"
        when = "is closing soon"

    line = f"{who}\n{urgency} — **{job.company}** {job.title} {when}."
    if announcement_url:
        line += f"\n[Original posting]({announcement_url})"
    return line
