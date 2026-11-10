"""Slash commands.

All replies are ephemeral: application status is personal, and a channel is
for postings rather than for other people's progress through them.
"""

from __future__ import annotations

from datetime import datetime, timezone

import discord

from ..config import ConfigError
from ..settings import TUNABLES
from ..stats import render, summarize
from .embeds import job_embed
from .views import job_view

MAX_EMBEDS_PER_REPLY = 5
JOBS_PER_PAGE = 15


def _timestamp(moment: datetime, style: str) -> str:
    return f"<t:{int(moment.timestamp())}:{style}>"


def _job_line(index: int, job, status: str | None) -> str:
    when = _timestamp(job.deadline, "R") if job.deadline else "no deadline listed"
    suffix = f" — {status}" if status else ""
    return f"`{index:>3}.` **{job.company}** — {job.title} · {when}{suffix}"


class JobPages(discord.ui.View):
    """Prev/Next paging for the full posting list.

    Ephemeral and short-lived by design: this is a browsing aid, not something
    worth persisting across restarts the way the applied buttons are.
    """

    def __init__(self, jobs, store, user_id: int) -> None:
        super().__init__(timeout=180)
        self._jobs = jobs
        self._store = store
        self._user_id = user_id
        self._page = 0
        self._pages = max(1, -(-len(jobs) // JOBS_PER_PAGE))
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.previous.disabled = self._page == 0
        self.next.disabled = self._page >= self._pages - 1

    def content(self) -> str:
        start = self._page * JOBS_PER_PAGE
        chunk = self._jobs[start : start + JOBS_PER_PAGE]
        lines = [
            _job_line(start + offset + 1, job, self._store.status_for(self._user_id, job.id))
            for offset, job in enumerate(chunk)
        ]
        header = f"**{len(self._jobs)} posting(s) tracked** · page {self._page + 1} of {self._pages}"
        return f"{header}\n" + "\n".join(lines)

    async def _turn(self, interaction: discord.Interaction, delta: int) -> None:
        self._page = max(0, min(self._pages - 1, self._page + delta))
        self._sync_buttons()
        await interaction.response.edit_message(content=self.content(), view=self)

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction: discord.Interaction, _button) -> None:
        await self._turn(interaction, -1)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary)
    async def next(self, interaction: discord.Interaction, _button) -> None:
        await self._turn(interaction, 1)


async def refuse_non_owner(interaction: discord.Interaction, bot) -> bool:
    """Reply and return True when the caller may not change settings.

    Settings decide when everyone in the server is reminded, so anyone else
    could silence the lot. Kept as one function rather than repeated inline, so
    a command added later cannot quietly omit the check.
    """
    if interaction.user.id == bot.config.owner_discord_id:
        return False
    await interaction.response.send_message(
        "Only the bot owner can change settings. `/config show` is open to everyone.",
        ephemeral=True,
    )
    return True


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

    @bot.tree.command(name="jobs", description="Every posting being tracked, with your status on each")
    async def jobs(interaction: discord.Interaction) -> None:
        service = bot.service
        if service is None or not service.tracked_jobs():
            await interaction.response.send_message(
                "Nothing tracked yet — the first portal check may still be pending.",
                ephemeral=True,
            )
            return

        undated = datetime.max.replace(tzinfo=timezone.utc)
        ordered = sorted(service.tracked_jobs(), key=lambda job: job.deadline or undated)
        view = JobPages(ordered, bot.store, interaction.user.id)
        await interaction.response.send_message(view.content(), view=view, ephemeral=True)

    @bot.tree.command(name="stats", description="Average CTC and stipend across posted roles")
    @discord.app_commands.describe(cgpa="Your CGPA: only count roles whose cutoff you clear")
    async def stats(
        interaction: discord.Interaction,
        cgpa: discord.app_commands.Range[float, 0, 10] | None = None,
    ) -> None:
        service = bot.service
        if service is None or not service.history():
            await interaction.response.send_message(
                "No data yet — the first portal check may still be pending.", ephemeral=True
            )
            return

        batch = bot.settings.target_batch
        await interaction.response.send_message(
            render(summarize(service.history(), cgpa), batch, cgpa), ephemeral=True
        )

    config_group = discord.app_commands.Group(
        name="config",
        description="View or change how the bot behaves (owner only)",
        # Hides the command from ordinary members. The owner check below is the
        # actual guard; this only keeps a command nobody else can use out of
        # their picker.
        default_permissions=discord.Permissions(manage_guild=True),
    )

    @config_group.command(name="show", description="Current settings")
    async def config_show(interaction: discord.Interaction) -> None:
        settings = bot.settings
        embed = discord.Embed(title="Settings", colour=discord.Colour(0x4E5D78))
        for tunable in TUNABLES:
            origin = "changed" if settings.is_customised(tunable.key) else "from .env"
            embed.add_field(
                name=tunable.label,
                value=f"{settings.display(tunable.key)}  ·  *{origin}*\n{tunable.help}",
                inline=False,
            )
        embed.set_footer(text="Change with /config set · restore with /config reset")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @config_group.command(name="set", description="Change a setting")
    @discord.app_commands.describe(setting="Which setting to change", value="New value")
    @discord.app_commands.choices(
        setting=[
            discord.app_commands.Choice(name=f"{t.label} (e.g. {t.example})", value=t.key)
            for t in TUNABLES
        ]
    )
    async def config_set(
        interaction: discord.Interaction,
        setting: discord.app_commands.Choice[str],
        value: str,
    ) -> None:
        if await refuse_non_owner(interaction, bot):
            return

        try:
            applied = bot.settings.set(setting.value, value)
        except ConfigError as exc:
            await interaction.response.send_message(f"Not changed — {exc}", ephemeral=True)
            return

        if setting.value == "poll_interval":
            bot.poll_loop.change_interval(minutes=bot.settings.poll_interval_minutes)

        await interaction.response.send_message(
            f"**{setting.name.split(' (')[0]}** is now **{applied}**.", ephemeral=True
        )

    @config_group.command(name="reset", description="Restore a setting to its .env value")
    @discord.app_commands.choices(
        setting=[discord.app_commands.Choice(name=t.label, value=t.key) for t in TUNABLES]
    )
    async def config_reset(
        interaction: discord.Interaction, setting: discord.app_commands.Choice[str]
    ) -> None:
        if await refuse_non_owner(interaction, bot):
            return

        restored = bot.settings.reset(setting.value)
        if setting.value == "poll_interval":
            bot.poll_loop.change_interval(minutes=bot.settings.poll_interval_minutes)
        await interaction.response.send_message(
            f"**{setting.name}** restored to **{restored}**.", ephemeral=True
        )

    bot.tree.add_command(config_group)

    @bot.tree.command(name="status", description="Whether the bot is healthy and what it is tracking")
    async def status(interaction: discord.Interaction) -> None:
        service = bot.service
        if service is None:
            await interaction.response.send_message("Still starting up.", ephemeral=True)
            return

        config = bot.config
        settings = bot.settings
        now = datetime.now(config.timezone)
        healthy = service.session_healthy

        embed = discord.Embed(
            title="RecruitSage alerts",
            colour=discord.Colour(0x4E5D78) if healthy else discord.Colour(0xC0392B),
        )
        embed.add_field(
            name="Portal session",
            value=(
                "Connected"
                if healthy
                else "Expired — checks are paused. Re-run `scripts.link_session`, "
                     "then restart the bot."
            ),
            inline=False,
        )

        if service.last_poll is None:
            checked = "Not yet — first check is due shortly."
        else:
            checked = _timestamp(service.last_poll, "R")
        embed.add_field(name="Last checked", value=checked, inline=True)

        if settings.active_window.contains(now):
            next_check = "Within the next few minutes"
        else:
            next_check = f"{settings.active_window.next_active(now):%H:%M} (quiet hours)"
        embed.add_field(name="Next check", value=next_check, inline=True)

        embed.add_field(
            name=f"Tracking (batch {settings.target_batch})",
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

        offsets = ", ".join(f"{hours:g}h" for hours in settings.nudge_offsets_hours)
        embed.add_field(
            name="Reminders",
            value=(
                f"{offsets} before each deadline, "
                f"only between {settings.active_window.start:%H:%M} and "
                f"{settings.active_window.end:%H:%M}"
            ),
            inline=False,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)
