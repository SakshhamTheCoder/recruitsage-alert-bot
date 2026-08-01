"""Entrypoint: wires config, portal session, store and Discord together."""

from __future__ import annotations

import asyncio
import logging
import random
import sys

import discord
import httpx
from discord.ext import commands, tasks

from .config import Config, ConfigError
from .poller import AlertService
from .portal import PortalClient, SupabaseSession, browser_headers
from .settings import Settings
from .store import Store
from .ui import register as register_views
from .ui.commands import register_commands

log = logging.getLogger("recruitsage")

REFRESH_TOKEN_KEY = "portal_refresh_token"


class AlertBot(commands.Bot):
    def __init__(self, config: Config, store: Store) -> None:
        intents = discord.Intents.default()
        # Needed to work out who has *not* applied yet. Without it the bot
        # falls back to pinging the whole role.
        intents.members = True
        super().__init__(command_prefix="!", intents=intents, help_command=None)

        self.config = config
        self.store = store
        self.settings = Settings(config, store)
        self._http_client: httpx.AsyncClient | None = None
        self.service: AlertService | None = None

    async def setup_hook(self) -> None:
        self._http_client = httpx.AsyncClient(timeout=30.0, headers=browser_headers())

        # A token rotated on refresh must be persisted, or the session dies at
        # the next restart. The stored value wins over .env for the same reason.
        stored_token = self.store.get_meta(REFRESH_TOKEN_KEY)
        session = SupabaseSession(
            api_url=self.config.portal_api_url,
            anon_key=self.config.portal_anon_key,
            client=self._http_client,
            refresh_token=stored_token or self.config.portal_refresh_token or None,
            email=self.config.portal_email or None,
            password=self.config.portal_password or None,
            on_token_rotated=lambda token: self.store.set_meta(REFRESH_TOKEN_KEY, token),
        )
        portal = PortalClient(self.config.portal_api_url, session, self._http_client)
        self.service = AlertService(self, self.config, self.settings, self.store, portal)

        register_views(self)
        self.poll_loop.change_interval(minutes=self.settings.poll_interval_minutes)
        self.poll_loop.start()
        self.dispatch_loop.start()

        guild = discord.Object(id=self.config.guild_id)
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)

    async def close(self) -> None:
        if self._http_client is not None:
            await self._http_client.aclose()
        await super().close()

    async def on_ready(self) -> None:
        log.info("Signed in as %s", self.user)
        self._warn_about_ping_permissions()

    def _warn_about_ping_permissions(self) -> None:
        """Check the bot can actually deliver the pings it is configured to send.

        A missing permission produces a message that looks correct but notifies
        nobody, which is indistinguishable from the bot not running.
        """
        guild = self.get_guild(self.config.guild_id)
        if guild is None:
            log.warning("Not in guild %s — check DISCORD_GUILD_ID.", self.config.guild_id)
            return

        targets = {
            "announcements": self.config.announce_channel_id,
            "reminders": self.config.reminder_channel_id,
        }
        channel = None
        for purpose, channel_id in targets.items():
            found = guild.get_channel(channel_id)
            if found is None:
                log.warning(
                    "Channel %s for %s not found in %s.", channel_id, purpose, guild.name
                )
                continue
            channel = found  # the ping check below needs any one of them

            permissions = found.permissions_for(guild.me)
            if not permissions.send_messages:
                log.warning("No permission to send %s in #%s.", purpose, found.name)
            if not permissions.embed_links:
                log.warning(
                    "No permission to embed links in #%s — postings will not render.",
                    found.name,
                )

        if channel is None:
            return
        permissions = channel.permissions_for(guild.me)

        # Mentioning @everyone, or a role not marked mentionable, needs the
        # Mention Everyone permission.
        if self.config.ping_everyone:
            target, needs_permission = "@everyone", True
        elif self.config.batch_role_id:
            role = guild.get_role(self.config.batch_role_id)
            if role is None:
                log.warning("Role %s not found in %s.", self.config.batch_role_id, guild.name)
                return
            target, needs_permission = f"@{role.name}", not role.mentionable
        else:
            return

        if needs_permission and not permissions.mention_everyone:
            log.warning(
                "Cannot ping %s — grant the bot 'Mention @everyone, @here and All Roles' "
                "in #%s, or mark the role mentionable. Alerts will post but notify nobody.",
                target,
                channel.name,
            )

    @tasks.loop(minutes=15)
    async def poll_loop(self) -> None:
        # Requests landing on the exact same second of every quarter hour are
        # the one pattern no person produces. Spread each check over the couple
        # of minutes after it is due.
        await asyncio.sleep(random.uniform(0, 150))
        try:
            await self.service.poll_portal()  # type: ignore[union-attr]
        except Exception:
            log.exception("Unhandled error while polling the portal")

    @tasks.loop(minutes=1)
    async def dispatch_loop(self) -> None:
        try:
            await self.service.dispatch_due()  # type: ignore[union-attr]
        except Exception:
            log.exception("Unhandled error while dispatching alerts")

    @poll_loop.before_loop
    @dispatch_loop.before_loop
    async def _wait_until_ready(self) -> None:
        await self.wait_until_ready()


async def _run() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
    )

    try:
        config = Config.from_env()
    except ConfigError as exc:
        log.error("%s", exc)
        return 1

    store = Store(config.database_path)
    bot = AlertBot(config, store)
    register_commands(bot)

    try:
        await bot.start(config.discord_token)
    except discord.LoginFailure:
        log.error("Discord rejected DISCORD_TOKEN. Check it in the developer portal.")
        return 1
    except discord.PrivilegedIntentsRequired:
        log.error(
            "Enable the Server Members intent for this bot at "
            "https://discord.com/developers/applications -> Bot -> Privileged Gateway Intents."
        )
        return 1
    finally:
        store.close()
    return 0


def main() -> int:
    try:
        return asyncio.run(_run())
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
