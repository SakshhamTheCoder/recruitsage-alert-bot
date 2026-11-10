"""The loop that turns portal state into Discord messages.

Two cadences run independently:

* `poll_portal` talks to RecruitSage every POLL_INTERVAL_MINUTES. It discovers
  new postings and syncs which ones the owner has already applied to.
* `dispatch_due` runs every minute against local state only. Separating them
  means a portal outage delays discovery but never stops a reminder that was
  already scheduled.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import discord

from .config import Config
from .settings import Settings
from .portal import Job, PortalAuthError, PortalClient, PortalError, is_open
from .scheduling import due_nudges, plan_announcement
from .store import Store
from .ui import job_embed, job_view, nudge_text

log = logging.getLogger(__name__)

# Beyond this many people still to remind, ping the role instead of naming
# everyone individually.
MAX_INDIVIDUAL_MENTIONS = 40


class AlertService:
    def __init__(
        self,
        bot: discord.Client,
        config: Config,
        settings: Settings,
        store: Store,
        portal: PortalClient,
    ):
        self._bot = bot
        self._config = config
        self._settings = settings
        self._store = store
        self._portal = portal
        # Latest fetch, kept in memory so reminders can render a full posting
        # without denormalising every field into SQLite.
        self._jobs: dict[str, Job] = {}
        # Every posting for the batch, closed ones too, from that same fetch.
        # Feeds /stats without a second portal request.
        self._history: list[Job] = []
        self._auth_failure_reported = False
        self._quiet_hours_logged = False
        self._last_poll: datetime | None = None
        self._session_dead = False
        # Announcements whose deadline moved after they were posted, waiting to
        # be re-rendered on the next dispatch.
        self._stale_announcements: set[str] = set()

    @property
    def last_poll(self) -> datetime | None:
        return self._last_poll

    @property
    def tracked_count(self) -> int:
        return len(self._jobs)

    @property
    def session_healthy(self) -> bool:
        return not self._auth_failure_reported

    def history(self) -> list[Job]:
        return list(self._history)

    def tracked_jobs(self) -> list[Job]:
        return list(self._jobs.values())

    def find_jobs(self, query: str, limit: int = 25) -> list[Job]:
        """Postings whose company or title contains `query`, soonest first."""
        needle = query.strip().casefold()
        undated = datetime.max.replace(tzinfo=timezone.utc)
        matches = [
            job
            for job in self._jobs.values()
            if needle in job.company.casefold() or needle in job.title.casefold()
        ]
        return sorted(matches, key=lambda job: job.deadline or undated)[:limit]

    def _now(self) -> datetime:
        return datetime.now(self._config.timezone)

    def jobs_open_for(self, discord_user_id: int) -> list[Job]:
        """Live postings this user has neither applied to nor skipped.

        Sorted by urgency; undated postings sort last rather than raising on a
        None comparison.
        """
        now = datetime.now(timezone.utc)
        undated = datetime.max.replace(tzinfo=timezone.utc)
        pending = [
            job
            for job in self._jobs.values()
            if self._store.status_for(discord_user_id, job.id) is None
            and (job.deadline is None or job.deadline > now)
        ]
        return sorted(pending, key=lambda job: job.deadline or undated)

    # -- portal side -------------------------------------------------------

    async def poll_portal(self) -> None:
        # Credentials that were rejected stay rejected, so retrying every
        # quarter hour only throws failed auth attempts at the portal until
        # someone notices.
        if self._session_dead:
            return

        # Don't read the portal at hours you could not act on anyway. Nothing is
        # lost: a posting found at 03:00 has its announcement held until the
        # window opens regardless, so discovering it at 07:00 is the same
        # outcome with none of the overnight traffic.
        now = self._now()
        # Always poll once per process, even in quiet hours. Reminders are sent
        # from the in-memory posting list, so a restart at 03:00 that skipped
        # its first poll would have nothing to remind anyone about until 07:00 --
        # losing exactly the last-chance nudges before an early deadline.
        first_poll = self._last_poll is None
        if not first_poll and not self._settings.active_window.contains(now):
            if not self._quiet_hours_logged:
                self._quiet_hours_logged = True
                resumes = self._settings.active_window.next_active(now)
                log.info("Outside active hours — next portal check at %s", resumes.strftime("%H:%M"))
            return
        self._quiet_hours_logged = False

        try:
            history = await self._portal.fetch_batch(self._settings.target_batch)
        except PortalAuthError as exc:
            await self._report_auth_failure(str(exc))
            return
        except PortalError as exc:
            log.error("Portal poll failed: %s", exc)
            return

        self._auth_failure_reported = False
        self._last_poll = now
        self._history = history
        # Closed postings are history only: announcing or tracking them would
        # post months-old openings into the channel.
        jobs = [job for job in history if is_open(job, now)]
        self._jobs = {job.id: job for job in jobs}

        known = self._store.known_job_ids()
        for job in jobs:
            if job.id in known:
                if self._store.deadline_for(job.id) != job.deadline:
                    self._stale_announcements.add(job.id)
                # Refreshes the title and deadline. The stored announce time is
                # deliberately left untouched, so an edited posting is not
                # re-announced.
                self._store.record_job(job, announce_at=now)
                continue
            announce_at = plan_announcement(now, self._localise(job.deadline), self._settings.active_window)
            self._store.record_job(job, announce_at=announce_at)
            log.info(
                "New posting %s (%s) — announcing at %s",
                job.title,
                job.company,
                announce_at.isoformat(),
            )

    def _localise(self, moment: datetime | None) -> datetime | None:
        return moment.astimezone(self._config.timezone) if moment else None

    async def _report_auth_failure(self, message: str) -> None:
        """Tell the owner the session needs re-linking, and stop polling."""
        log.error("%s", message)
        if self._auth_failure_reported:
            return
        self._auth_failure_reported = True
        self._session_dead = True
        log.error("Polling paused until credentials are fixed and the bot restarted.")

        notice = (
            f"<@{self._config.owner_discord_id}> **RecruitSage alerts are paused.**\n\n"
            f"{message}\n\n"
            "Nothing will be checked until the session is relinked and the bot "
            "restarted."
        )

        try:
            owner = await self._bot.fetch_user(self._config.owner_discord_id)
            await owner.send(notice)
            return
        except discord.HTTPException as exc:
            # Server-member DMs are off by default for many people, so a failed
            # DM must not be the end of it -- a silently dead bot is the whole
            # failure this is meant to prevent.
            log.warning("Could not DM the owner (%s); falling back to the channel.", exc)

        channel = self._bot.get_channel(self._config.announce_channel_id)
        if channel is None:
            log.error("Could not reach the announce channel to report the failure either.")
            return
        try:
            await channel.send(notice)
        except discord.HTTPException as exc:
            log.error("Could not post the auth failure notice: %s", exc)

    # -- discord side ------------------------------------------------------

    async def dispatch_due(self) -> None:
        announce_channel = self._bot.get_channel(self._config.announce_channel_id)
        if announce_channel is None:
            log.error("Announce channel %s not found.", self._config.announce_channel_id)
            return

        reminder_channel = self._bot.get_channel(self._config.reminder_channel_id)
        if reminder_channel is None:
            log.error(
                "Reminder channel %s not found — sending reminders to the announce "
                "channel instead.",
                self._config.reminder_channel_id,
            )
            reminder_channel = announce_channel

        await self._announce_new(announce_channel)
        # Before the nudges, so a reminder never points back at an announcement
        # still showing the old deadline.
        await self._refresh_moved_deadlines(announce_channel)
        await self._send_due_nudges(reminder_channel)

    async def _announce_new(self, channel: discord.abc.Messageable) -> None:
        for job_id in self._store.jobs_awaiting_announcement(self._now()):
            job = self._jobs.get(job_id)
            if job is None:
                continue  # vanished from the portal before we announced it
            applied, skipped = self._store.applied_counts(job.id)
            try:
                message = await channel.send(
                    content=self._role_mention(),
                    embed=job_embed(job, applied, skipped),
                    view=job_view(job),
                    allowed_mentions=self._allowed_mentions(),
                )
            except discord.HTTPException as exc:
                log.error("Failed to announce %s: %s", job.title, exc)
                continue
            self._store.mark_announced(job.id, message.id)
            log.info("Announced %s (%s)", job.title, job.company)

    async def _refresh_moved_deadlines(
        self, channel: discord.TextChannel | discord.Thread
    ) -> None:
        """Re-render announcements whose deadline changed since they were sent.

        Postings do get extended, and an embed left showing the old time is
        worse than one that never existed: people plan around a deadline that is
        no longer real. Only postings whose deadline actually moved are edited,
        so an ordinary tick sends nothing.

        The pending set is in memory, so a restart between the poll that noticed
        the change and this tick drops the edit. Reminders and every command read
        the stored deadline, which is already correct by then -- what is lost is
        one stale embed, never an alert.
        """
        while self._stale_announcements:
            job_id = self._stale_announcements.pop()
            job = self._jobs.get(job_id)
            message_id = self._store.message_id_for(job_id)
            # Seeded postings carry no message to edit, and one that vanished
            # from the portal has nothing left to render.
            if job is None or message_id is None:
                continue

            applied, skipped = self._store.applied_counts(job_id)
            try:
                await channel.get_partial_message(message_id).edit(
                    embed=job_embed(job, applied, skipped), view=job_view(job)
                )
            except discord.NotFound:
                log.info("Announcement for %s was deleted; nothing to refresh", job.title)
            except discord.HTTPException as exc:
                log.warning("Could not refresh the embed for %s: %s", job.title, exc)
            else:
                log.info("Refreshed %s (%s) — deadline moved", job.title, job.company)

    async def _send_due_nudges(self, channel: discord.abc.Messageable) -> None:
        now = self._now()
        for job_id in self._store.announced_job_ids():
            job = self._jobs.get(job_id)
            if job is None:
                continue  # no longer on the portal
            deadline = self._localise(job.deadline)
            if deadline is None:
                continue

            anchor = self._localise(self._store.first_seen_for(job_id)) or now
            pending = [
                nudge
                for nudge in due_nudges(
                    deadline,
                    self._settings.nudge_offsets_hours,
                    self._settings.active_window,
                    anchor=anchor,
                    now=now,
                )
                if not self._store.already_sent(job_id, nudge.key)
            ]
            if not pending:
                continue

            # Offsets normally come due one at a time, minutes apart. A deadline
            # that moves earlier makes every slot it skipped past due at once,
            # and two identical "last chance" pings a second apart help nobody.
            # Send the most urgent; the ones it overtook have been answered by it.
            most_urgent = min(pending, key=lambda nudge: nudge.offset_hours)
            for overtaken in pending:
                if overtaken is not most_urgent:
                    self._store.mark_sent(job_id, overtaken.key)
                    log.info(
                        "Dropping %s for %s — overtaken by %s",
                        overtaken.key,
                        job.title,
                        most_urgent.key,
                    )
            await self._send_nudge(channel, job, most_urgent.key)

    async def _send_nudge(self, channel: discord.abc.Messageable, job: Job, kind: str) -> None:
        mentions = self._pending_mentions(job.id)
        if not mentions:
            # Everyone has applied or opted out. Record it so we do not
            # reconsider this reminder on every tick.
            self._store.mark_sent(job.id, kind)
            log.info("Skipping %s for %s — nobody left to remind", kind, job.title)
            return

        # A reply only works within one channel. When reminders live somewhere
        # else, link back to the announcement instead so the original posting is
        # still one click away.
        reference = None
        announcement_url = None
        message_id = self._store.message_id_for(job.id)
        same_channel = self._config.reminder_channel_id == self._config.announce_channel_id

        if message_id and same_channel:
            reference = discord.MessageReference(
                message_id=message_id,
                channel_id=self._config.announce_channel_id,
                fail_if_not_exists=False,
            )
        elif message_id:
            announcement_url = (
                f"https://discord.com/channels/{self._config.guild_id}"
                f"/{self._config.announce_channel_id}/{message_id}"
            )

        try:
            await channel.send(
                nudge_text(job, mentions, announcement_url),
                view=job_view(job),
                reference=reference,
                allowed_mentions=self._allowed_mentions(),
            )
        except discord.HTTPException as exc:
            log.error("Failed to send %s for %s: %s", kind, job.title, exc)
            return

        self._store.mark_sent(job.id, kind)
        log.info("Sent %s for %s to %d recipient(s)", kind, job.title, len(mentions))

    def _role_mention(self) -> str:
        """The ping that heads a new announcement."""
        if self._config.ping_everyone:
            return "@everyone"
        if self._config.batch_role_id:
            return f"<@&{self._config.batch_role_id}>"
        return ""

    def _allowed_mentions(self) -> discord.AllowedMentions:
        """Mentions in bot messages are inert unless explicitly permitted."""
        return discord.AllowedMentions(everyone=True, roles=True, users=True)

    def _pending_mentions(self, job_id: str) -> list[str]:
        """Who still needs reminding about this posting.

        Falls back to a role-wide ping when member data is unavailable, which
        happens if the Server Members intent has not been enabled.
        """
        guild = self._bot.get_guild(self._config.guild_id)
        settled = self._store.users_settled_on(job_id)

        if guild is None:
            return [] if self._config.owner_discord_id in settled else [
                f"<@{self._config.owner_discord_id}>"
            ]

        # Whoever is in the server (or the role) right now, so anyone who joined
        # since the posting appeared is reminded from their first reminder on.
        if self._config.ping_everyone:
            candidates = list(guild.members)
            fallback = "@everyone"
        elif self._config.batch_role_id:
            role = guild.get_role(self._config.batch_role_id)
            if role is None:
                log.warning("Role %s not found in guild.", self._config.batch_role_id)
                return []
            candidates = list(role.members)
            fallback = role.mention
        else:
            return [] if self._config.owner_discord_id in settled else [
                f"<@{self._config.owner_discord_id}>"
            ]

        if not candidates:
            log.warning(
                "No member list available — enable the Server Members intent to skip "
                "people who already applied. Pinging everyone for now."
            )
            return [fallback]

        pending = [
            member.mention
            for member in candidates
            if not member.bot and member.id not in settled
        ]
        # Each mention costs ~22 characters and Discord caps a message at 2000,
        # so past a point naming people individually stops fitting. Falling back
        # keeps the reminder going out.
        if len(pending) > MAX_INDIVIDUAL_MENTIONS:
            return [fallback]
        return pending
