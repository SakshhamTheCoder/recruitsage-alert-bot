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
from .store import Store
from .ui import job_embed, register as register_views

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
            refresh_token=stored_token or self.config.portal_refresh_token,
            client=self._http_client,
            on_token_rotated=lambda token: self.store.set_meta(REFRESH_TOKEN_KEY, token),
        )
        portal = PortalClient(self.config.portal_api_url, session, self._http_client)
        self.service = AlertService(self, self.config, self.store, portal)

        register_views(self)
        self.poll_loop.change_interval(minutes=self.config.poll_interval_minutes)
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


def _register_commands(bot: AlertBot) -> None:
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

        embeds = [job_embed(job, *bot.store.applied_counts(job.id)) for job in open_jobs[:5]]
        note = "" if len(open_jobs) <= 5 else f"\nShowing 5 of {len(open_jobs)}."
        await interaction.response.send_message(
            f"**{len(open_jobs)} posting(s) still open for you.**{note}",
            embeds=embeds,
            ephemeral=True,
        )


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
    _register_commands(bot)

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
