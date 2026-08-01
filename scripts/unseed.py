"""Put one posting back in the announcement queue, to test the alert path.

Seeding marks every existing posting as already announced, which means the
announcement and the buttons under it are not exercised until a genuinely new
job appears. This re-queues one so you can watch the whole chain work now
rather than discovering a problem on a deadline that matters.

    python -m scripts.unseed              # numbered list of open postings
    python -m scripts.unseed 3            # re-queue number 3
    python -m scripts.unseed goldman      # or match on company / title

Closed postings are hidden; pass --all to include them.

The posting is announced on the next dispatch tick, within a minute, provided
the current time is inside your active hours.
"""

from __future__ import annotations

import sys
from datetime import datetime

from bot.config import Config, ConfigError
from bot.portal.models import parse_timestamp
from bot.store import Store

# Well above any realistic number of open postings, so the numbering below
# covers everything rather than silently truncating.
LOOKUP_LIMIT = 500


def describe(number: int, row) -> str:
    deadline = parse_timestamp(row["deadline_utc"])
    when = deadline.strftime("%d %b %H:%M UTC") if deadline else "no deadline listed"
    state = "queued" if row["announced_at_utc"] is None else "announced"
    return f"  {number:>3}. {row['company']} — {row['title']}\n       {when} · {state}"


def matches_query(row, query: str) -> bool:
    """Every word of the query must appear in the company or title.

    Word-wise rather than substring so a whole line pasted back from the
    listing still matches, punctuation and all.
    """
    haystack = f"{row['company']} {row['title']}".casefold()
    words = [word for word in query.casefold().split() if word not in {"-", "—", "/"}]
    return all(word.strip("—-/,.") in haystack for word in words)


def main() -> int:
    try:
        config = Config.from_env()
    except ConfigError as exc:
        print(f"Configuration problem: {exc}")
        return 1

    arguments = sys.argv[1:]
    include_expired = "--all" in arguments
    query = " ".join(arg for arg in arguments if arg != "--all").strip()

    store = Store(config.database_path)
    try:
        # One ordered list underpins everything, so a number shown by a filtered
        # search means the same posting when it is typed back.
        rows = store.search_jobs("", limit=LOOKUP_LIMIT, include_expired=include_expired)
        numbered = list(enumerate(rows, start=1))

        if not rows:
            print(
                "No open postings stored. Run `python -m scripts.seed` first, "
                "or pass --all to include closed ones."
            )
            return 1

        if not query:
            print(f"{len(rows)} open posting(s), soonest deadline first:\n")
            for number, row in numbered:
                print(describe(number, row))
            print("\nRe-queue one with:  python -m scripts.unseed <number>")
            return 0

        if query.isdigit():
            choice = int(query)
            if not 1 <= choice <= len(rows):
                print(f"There is no posting {choice}. Run without arguments to list them.")
                return 1
            selected = [numbered[choice - 1]]
        else:
            selected = [pair for pair in numbered if matches_query(pair[1], query)]

        if not selected:
            print(f"Nothing matched {query!r}. Run without arguments to list postings.")
            return 1

        if len(selected) > 1:
            print(f"{len(selected)} postings matched {query!r}:\n")
            for number, row in selected:
                print(describe(number, row))
            print("\nPick one by number:  python -m scripts.unseed <number>")
            return 1

        _, row = selected[0]
        now = datetime.now(config.timezone)
        store.reset_announcement(row["id"], announce_at=now)
        cleared = store.clear_all_statuses(row["id"])

        print(f"Re-queued: {row['company']} — {row['title']}")
        if cleared:
            print(f"Cleared {cleared} applied/skipped mark(s) so the tally starts fresh.")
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
