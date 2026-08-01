"""The buttons under each posting.

These are `DynamicItem`s rather than a plain View so the job id lives inside
the button's custom_id. That means a button clicked weeks after the bot last
restarted still works -- there is no in-memory view to expire.
"""

from __future__ import annotations

import logging
import re

import discord

from ..portal.models import Job
from .embeds import footer_text

log = logging.getLogger(__name__)

APPLIED = "applied"
SKIPPED = "skipped"


class _StatusButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"rsage:(?P<status>applied|skipped):(?P<job_id>[\w-]+)",
):
    """Records a per-user decision about one posting."""

    def __init__(self, status: str, job_id: str, label: str, style: discord.ButtonStyle):
        self.status = status
        self.job_id = job_id
        super().__init__(
            discord.ui.Button(
                label=label,
                style=style,
                custom_id=f"rsage:{status}:{job_id}",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match[str]):
        status = match["status"]
        job_id = match["job_id"]
        if status == APPLIED:
            return cls(APPLIED, job_id, "I applied", discord.ButtonStyle.success)
        return cls(SKIPPED, job_id, "Not for me", discord.ButtonStyle.secondary)

    async def callback(self, interaction: discord.Interaction) -> None:
        store = interaction.client.store  # type: ignore[attr-defined]
        user_id = interaction.user.id

        # Clicking the same button twice undoes it, so a misclick is recoverable
        # without needing a third button.
        if store.status_for(user_id, self.job_id) == self.status:
            store.clear_status(user_id, self.job_id)
            message = (
                "Undone — you'll get reminders for this one again."
                if self.status == APPLIED
                else "Undone — this posting is back in your reminders."
            )
        else:
            store.set_status(user_id, self.job_id, self.status)
            message = (
                "Marked as applied. No more reminders for this one."
                if self.status == APPLIED
                else "Skipped. You won't be pinged about this again."
            )

        await interaction.response.send_message(message, ephemeral=True)
        await self._refresh_footer(interaction)

    async def _refresh_footer(self, interaction: discord.Interaction) -> None:
        """Keep the applied/skipped tally on the embed current."""
        store = interaction.client.store  # type: ignore[attr-defined]
        applied, skipped = store.applied_counts(self.job_id)
        message = interaction.message
        if message is None or not message.embeds:
            return
        if message.flags.ephemeral:
            # An ephemeral reply (from /job) cannot be edited this way. The
            # click is recorded either way; only the visible tally is skipped.
            return
        embed = message.embeds[0]
        embed.set_footer(text=footer_text(applied, skipped))
        try:
            await message.edit(embed=embed)
        except discord.HTTPException as exc:
            log.warning("Could not update embed footer for job %s: %s", self.job_id, exc)


def job_view(job: Job) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(_StatusButton(APPLIED, job.id, "I applied", discord.ButtonStyle.success))
    view.add_item(_StatusButton(SKIPPED, job.id, "Not for me", discord.ButtonStyle.secondary))
    # A link button beats relying on the embed title: it is an obvious target,
    # and it sits next to the action you take straight after opening the page.
    view.add_item(
        discord.ui.Button(label="Open posting", style=discord.ButtonStyle.link, url=job.url)
    )
    # Some postings are applied to on the company's own site rather than the
    # portal, and that link is the one that matters when so.
    if job.apply_url:
        view.add_item(
            discord.ui.Button(
                label="Apply on company site",
                style=discord.ButtonStyle.link,
                url=job.apply_url,
            )
        )
    if job.jd_url:
        view.add_item(
            discord.ui.Button(
                label="Job description", style=discord.ButtonStyle.link, url=job.jd_url
            )
        )
    return view


def register(bot: discord.Client) -> None:
    bot.add_dynamic_items(_StatusButton)


__all__ = ["APPLIED", "SKIPPED", "job_view", "register"]
