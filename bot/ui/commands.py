"""Slash commands.

All replies are ephemeral: application status is personal, and a channel is
for postings rather than for other people's progress through them.
"""

from __future__ import annotations

from datetime import datetime, timezone

import discord

from .embeds import job_embed
from .views import job_view

MAX_EMBEDS_PER_REPLY = 5


def _timestamp(moment: datetime, style: str) -> str:
    return f"<t:{int(moment.timestamp())}:{style}>"


def register_commands(bot) -> None:
    @bot.tree.command(name="pending", description="Open postings you have not applied to yet")
    async def pending(interaction: discord.Interaction) -> None:
        service = bot.service
        if service is None:
            await interaction.response.send_message("Still starting up.", ephemeral=True)
            return

        open_jobs = service.jobs_open_for(interaction.user.id)
        if not open_jobs:
            await interaction.response.send_message(
                "Nothing outstanding — you're on top of everything.", ephemeral=True
            )
            return

        shown = open_jobs[:MAX_EMBEDS_PER_REPLY]
        note = "" if len(open_jobs) <= MAX_EMBEDS_PER_REPLY else (
            f"\nShowing the {MAX_EMBEDS_PER_REPLY} closing soonest, of {len(open_jobs)}."
        )
        await interaction.response.send_message(
            f"**{len(open_jobs)} posting(s) still open for you.**{note}",
            embeds=[job_embed(job, *bot.store.applied_counts(job.id)) for job in shown],
            ephemeral=True,
        )

    @bot.tree.command(name="applied", description="Postings you have marked as applied")
    async def applied(interaction: discord.Interaction) -> None:
        service = bot.service
        if service is None:
            await interaction.response.send_message("Still starting up.", ephemeral=True)
            return

        applied_ids = bot.store.jobs_applied_by(interaction.user.id)
        if not applied_ids:
            await interaction.response.send_message(
                "You haven't marked anything as applied yet. Use the button under a "
                "posting, or `/job` to find one.",
                ephemeral=True,
            )
            return

        known = {job.id: job for job in service.tracked_jobs()}
        lines = []
        for job_id in applied_ids:
            job = known.get(job_id)
            lines.append(f"- {job.company} — {job.title}" if job else f"- (posting {job_id[:8]}, no longer listed)")

        body = "\n".join(sorted(lines))
        await interaction.response.send_message(
            f"**Applied to {len(applied_ids)} posting(s).**\n{body[:3800]}", ephemeral=True
        )

    @bot.tree.command(name="job", description="Find a posting by company or title, with buttons")
    @discord.app_commands.describe(query="Company or role, e.g. goldman or analyst")
    async def job(interaction: discord.Interaction, query: str) -> None:
        service = bot.service
        if service is None:
            await interaction.response.send_message("Still starting up.", ephemeral=True)
            return

        matches = service.find_jobs(query)
        if not matches:
            await interaction.response.send_message(
                f"Nothing matched **{query}**. Try part of the company name.", ephemeral=True
            )
            return

        # One match gets its buttons, so this doubles as a way to mark a posting
        # you scrolled past or that predates the bot.
        if len(matches) == 1:
            found = matches[0]
            await interaction.response.send_message(
                embed=job_embed(found, *bot.store.applied_counts(found.id)),
                view=job_view(found),
                ephemeral=True,
            )
            return

        listing = "\n".join(f"- {job.company} — {job.title}" for job in matches[:15])
        await interaction.response.send_message(
            f"**{len(matches)} postings matched.** Narrow it down:\n{listing}", ephemeral=True
        )

    @bot.tree.command(name="status", description="Whether the bot is healthy and what it is tracking")
    async def status(interaction: discord.Interaction) -> None:
        service = bot.service
        if service is None:
            await interaction.response.send_message("Still starting up.", ephemeral=True)
            return

        config = bot.config
        now = datetime.now(config.timezone)
        healthy = service.session_healthy

        embed = discord.Embed(
            title="RecruitSage alerts",
            colour=discord.Colour(0x4E5D78) if healthy else discord.Colour(0xC0392B),
        )
        embed.add_field(
            name="Portal session",
            value="Connected" if healthy else "Expired — re-run `scripts.link_session`",
            inline=False,
        )

        if service.last_poll is None:
            checked = "Not yet — first check is due shortly."
        else:
            checked = _timestamp(service.last_poll, "R")
        embed.add_field(name="Last checked", value=checked, inline=True)

        if config.active_window.contains(now):
            next_check = "Within the next few minutes"
        else:
            next_check = f"{config.active_window.next_active(now):%H:%M} (quiet hours)"
        embed.add_field(name="Next check", value=next_check, inline=True)

        embed.add_field(
            name=f"Tracking (batch {config.target_batch})",
            value=f"{service.tracked_count} posting(s)",
            inline=True,
        )

        applied, skipped = bot.store.user_totals(interaction.user.id)
        open_count = len(service.jobs_open_for(interaction.user.id))
        embed.add_field(
            name="You",
            value=f"{applied} applied · {skipped} skipped · {open_count} still open",
            inline=False,
        )

        offsets = ", ".join(f"{hours:g}h" for hours in config.nudge_offsets_hours)
        embed.add_field(
            name="Reminders",
            value=(
                f"{offsets} before each deadline, "
                f"only between {config.active_window.start:%H:%M} and "
                f"{config.active_window.end:%H:%M}"
            ),
            inline=False,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)
