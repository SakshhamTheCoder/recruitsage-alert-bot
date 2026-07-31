"""Put one posting back in the announcement queue, to test the alert path.

Seeding marks every existing posting as already announced, which means the
announcement and the buttons under it are not exercised until a genuinely new
job appears. This re-queues one so you can watch the whole chain work now
rather than discovering a problem on a deadline that matters.

    python -m scripts.unseed                 # list postings
    python -m scripts.unseed goldman         # re-queue a matching posting

The posting is announced on the next dispatch tick, within a minute, provided
the current time is inside your active hours.
"""

from __future__ import annotations

import sys
from datetime import datetime

from bot.config import Config, ConfigError
from bot.portal.models import parse_timestamp
from bot.store import Store


def describe(row) -> str:
    deadline = parse_timestamp(row["deadline_utc"])
    when = deadline.strftime("%d %b %H:%M UTC") if deadline else "no deadline listed"
    state = "queued" if row["announced_at_utc"] is None else "announced"
    return f"  {row['company']} — {row['title']}\n      {when} · {state}"


def main() -> int:
    try:
        config = Config.from_env()
    except ConfigError as exc:
        print(f"Configuration problem: {exc}")
        return 1

    store = Store(config.database_path)
    try:
        query = " ".join(sys.argv[1:]).strip()

        if not query:
            rows = store.search_jobs("", limit=15)
            if not rows:
                print("No postings stored yet. Run `python -m scripts.seed` first.")
                return 1
            print(f"{len(rows)} of the stored postings, soonest deadline first:\n")
            for row in rows:
                print(describe(row))
            print("\nRe-queue one with:  python -m scripts.unseed <company or title>")
            return 0

        matches = store.search_jobs(query, limit=10)
        if not matches:
            print(f"Nothing matched {query!r}. Run without arguments to list postings.")
            return 1
        if len(matches) > 1:
            print(f"{len(matches)} postings matched {query!r}. Narrow it down:\n")
            for row in matches:
                print(describe(row))
            return 1

        row = matches[0]
        now = datetime.now(config.timezone)
        store.reset_announcement(row["id"], announce_at=now)

        print(f"Re-queued: {row['company']} — {row['title']}")
        if config.active_window.contains(now):
            print("It will be announced within a minute, with buttons attached.")
        else:
            resumes = config.active_window.next_active(now)
            print(f"Outside active hours — it will be announced at {resumes:%H:%M}.")
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
