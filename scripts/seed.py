"""Mark everything currently on the portal as already announced.

Without this, the very first run treats every open posting as a new discovery
and dumps all of them into the channel at once. Seeding records them quietly
instead, so only genuinely new postings get announced from then on.

Deadline reminders still apply to seeded postings -- this suppresses the
announcement burst, not the reminders.

    python -m scripts.seed

Safe to re-run; postings already known are left untouched.
"""

from __future__ import annotations

import asyncio
from datetime import datetime

import httpx

from bot.config import Config, ConfigError
from bot.portal import PortalAuthError, PortalClient, PortalError, SupabaseSession
from bot.store import Store

REFRESH_TOKEN_KEY = "portal_refresh_token"


async def seed() -> int:
    try:
        config = Config.from_env()
    except ConfigError as exc:
        print(f"Configuration problem: {exc}")
        return 1

    store = Store(config.database_path)
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            session = SupabaseSession(
                api_url=config.portal_api_url,
                anon_key=config.portal_anon_key,
                refresh_token=store.get_meta(REFRESH_TOKEN_KEY) or config.portal_refresh_token,
                client=client,
                on_token_rotated=lambda token: store.set_meta(REFRESH_TOKEN_KEY, token),
            )
            portal = PortalClient(config.portal_api_url, session, client)

            try:
                jobs = await portal.fetch_jobs(config.target_batch)
                applied = await portal.fetch_applied_job_ids(config.portal_email)
            except PortalAuthError as exc:
                print(f"{exc}")
                return 1
            except PortalError as exc:
                print(f"Could not read the portal: {exc}")
                return 1

        already_known = store.known_job_ids()
        now = datetime.now(config.timezone)
        seeded = 0
        for job in jobs:
            if job.id in already_known:
                continue
            store.record_job(job, announce_at=now)
            store.mark_announced(job.id, message_id=None)
            seeded += 1

        store.sync_portal_applications(config.owner_discord_id, applied)

        print(f"Found {len(jobs)} posting(s) open to batch {config.target_batch}.")
        print(f"Seeded {seeded} as already announced; {len(jobs) - seeded} were already known.")
        print(f"You have applied to {len(applied)} of them according to the portal.")
        print("\nNew postings from now on will be announced normally.")
        return 0
    finally:
        store.close()


def main() -> int:
    return asyncio.run(seed())


if __name__ == "__main__":
    raise SystemExit(main())
