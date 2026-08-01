"""Local state: which jobs we know about, what we have already sent, and who
has applied.

SQLite is accessed synchronously. The database holds a few hundred rows at
most and every statement here is indexed, so the time spent blocking the event
loop is far below the cost of the HTTP calls around it.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .portal.models import Job, parse_timestamp

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id                TEXT PRIMARY KEY,
    title             TEXT NOT NULL,
    company           TEXT NOT NULL,
    deadline_utc      TEXT,
    first_seen_utc    TEXT NOT NULL,
    announce_at_utc   TEXT,
    announced_at_utc  TEXT,
    message_id        INTEGER
);

CREATE TABLE IF NOT EXISTS sent_alerts (
    job_id    TEXT NOT NULL,
    kind      TEXT NOT NULL,
    sent_utc  TEXT NOT NULL,
    PRIMARY KEY (job_id, kind)
);

-- status is 'applied' or 'skipped', set only by the buttons under a posting.
CREATE TABLE IF NOT EXISTS user_job_status (
    discord_user_id INTEGER NOT NULL,
    job_id          TEXT NOT NULL,
    status          TEXT NOT NULL,
    updated_utc     TEXT NOT NULL,
    PRIMARY KEY (discord_user_id, job_id)
);

CREATE INDEX IF NOT EXISTS idx_status_job ON user_job_status (job_id);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, path: str) -> None:
        database = Path(path)
        database.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(database, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(SCHEMA)
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    # -- job bookkeeping ---------------------------------------------------

    def known_job_ids(self) -> set[str]:
        rows = self._db.execute("SELECT id FROM jobs").fetchall()
        return {row["id"] for row in rows}

    def record_job(self, job: Job, announce_at: datetime) -> None:
        """Insert a newly discovered job. Existing rows keep their schedule."""
        self._db.execute(
            """
            INSERT INTO jobs (id, title, company, deadline_utc, first_seen_utc, announce_at_utc)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                title        = excluded.title,
                company      = excluded.company,
                deadline_utc = excluded.deadline_utc
            """,
            (
                job.id,
                job.title,
                job.company,
                job.deadline.isoformat() if job.deadline else None,
                _utc_now_iso(),
                announce_at.astimezone(timezone.utc).isoformat(),
            ),
        )
        self._db.commit()

    def jobs_awaiting_announcement(self, now: datetime) -> list[str]:
        rows = self._db.execute(
            """
            SELECT id FROM jobs
            WHERE announced_at_utc IS NULL AND announce_at_utc <= ?
            ORDER BY announce_at_utc
            """,
            (now.astimezone(timezone.utc).isoformat(),),
        ).fetchall()
        return [row["id"] for row in rows]

    def mark_announced(self, job_id: str, message_id: int | None) -> None:
        """Record that a posting no longer needs announcing.

        `message_id` is None for postings seeded on first run: there is no
        message to reply to, but deadline reminders still apply.
        """
        self._db.execute(
            "UPDATE jobs SET announced_at_utc = ?, message_id = ? WHERE id = ?",
            (_utc_now_iso(), message_id, job_id),
        )
        self._db.commit()

    def message_id_for(self, job_id: str) -> int | None:
        row = self._db.execute(
            "SELECT message_id FROM jobs WHERE id = ?", (job_id,)
        ).fetchone()
        return row["message_id"] if row else None

    def announced_job_ids(self) -> set[str]:
        rows = self._db.execute(
            "SELECT id FROM jobs WHERE announced_at_utc IS NOT NULL"
        ).fetchall()
        return {row["id"] for row in rows}

    def search_jobs(
        self, text: str, limit: int = 10, include_expired: bool = False
    ) -> list[sqlite3.Row]:
        """Postings matching `text` in title or company, soonest deadline first.

        Closed postings are excluded by default. The portal never deletes them,
        so including them means months of dead openings sort to the top.
        """
        pattern = f"%{text.strip()}%"
        expiry_clause = (
            "" if include_expired else "AND (deadline_utc IS NULL OR deadline_utc > ?)"
        )
        params: list = [pattern, pattern]
        if not include_expired:
            params.append(_utc_now_iso())
        params.append(limit)

        return self._db.execute(
            f"""
            SELECT id, title, company, deadline_utc, announced_at_utc
            FROM jobs
            WHERE (title LIKE ? OR company LIKE ?) {expiry_clause}
            ORDER BY deadline_utc IS NULL, deadline_utc
            LIMIT ?
            """,
            params,
        ).fetchall()

    def reset_announcement(self, job_id: str, announce_at: datetime) -> None:
        """Put a posting back in the queue as though it had never been sent.

        Clears the reminder history too, so the posting behaves exactly like a
        fresh discovery rather than one whose nudges were already spent.
        """
        self._db.execute(
            """
            UPDATE jobs
            SET announced_at_utc = NULL, message_id = NULL, announce_at_utc = ?
            WHERE id = ?
            """,
            (announce_at.astimezone(timezone.utc).isoformat(), job_id),
        )
        self._db.execute("DELETE FROM sent_alerts WHERE job_id = ?", (job_id,))
        self._db.commit()

    def clear_all_statuses(self, job_id: str) -> int:
        """Forget everyone's applied/skipped mark for one posting.

        Used when replaying a posting for testing, so the tally starts from
        nothing as it would on a genuinely new one.
        """
        cursor = self._db.execute(
            "DELETE FROM user_job_status WHERE job_id = ?", (job_id,)
        )
        self._db.commit()
        return cursor.rowcount

    def user_totals(self, discord_user_id: int) -> tuple[int, int]:
        """(applied, skipped) across every posting, for this user."""
        rows = self._db.execute(
            "SELECT status, COUNT(*) AS total FROM user_job_status WHERE discord_user_id = ? GROUP BY status",
            (discord_user_id,),
        ).fetchall()
        counts = {row["status"]: row["total"] for row in rows}
        return counts.get("applied", 0), counts.get("skipped", 0)

    def jobs_applied_by(self, discord_user_id: int) -> set[str]:
        rows = self._db.execute(
            "SELECT job_id FROM user_job_status WHERE discord_user_id = ? AND status = 'applied'",
            (discord_user_id,),
        ).fetchall()
        return {row["job_id"] for row in rows}

    def first_seen_for(self, job_id: str) -> datetime | None:
        """When the posting was discovered. Anchors the reminder schedule so it
        stays identical across restarts."""
        row = self._db.execute(
            "SELECT first_seen_utc FROM jobs WHERE id = ?", (job_id,)
        ).fetchone()
        return parse_timestamp(row["first_seen_utc"]) if row else None

    def deadline_for(self, job_id: str) -> datetime | None:
        row = self._db.execute(
            "SELECT deadline_utc FROM jobs WHERE id = ?", (job_id,)
        ).fetchone()
        return parse_timestamp(row["deadline_utc"]) if row else None

    # -- alert de-duplication ---------------------------------------------

    def already_sent(self, job_id: str, kind: str) -> bool:
        row = self._db.execute(
            "SELECT 1 FROM sent_alerts WHERE job_id = ? AND kind = ?", (job_id, kind)
        ).fetchone()
        return row is not None

    def mark_sent(self, job_id: str, kind: str) -> None:
        self._db.execute(
            "INSERT OR IGNORE INTO sent_alerts (job_id, kind, sent_utc) VALUES (?, ?, ?)",
            (job_id, kind, _utc_now_iso()),
        )
        self._db.commit()

    # -- per-user application status ---------------------------------------

    def set_status(self, discord_user_id: int, job_id: str, status: str) -> None:
        self._db.execute(
            """
            INSERT INTO user_job_status (discord_user_id, job_id, status, updated_utc)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(discord_user_id, job_id) DO UPDATE SET
                status      = excluded.status,
                updated_utc = excluded.updated_utc
            """,
            (discord_user_id, job_id, status, _utc_now_iso()),
        )
        self._db.commit()

    def clear_status(self, discord_user_id: int, job_id: str) -> None:
        self._db.execute(
            "DELETE FROM user_job_status WHERE discord_user_id = ? AND job_id = ?",
            (discord_user_id, job_id),
        )
        self._db.commit()

    def status_for(self, discord_user_id: int, job_id: str) -> str | None:
        row = self._db.execute(
            "SELECT status FROM user_job_status WHERE discord_user_id = ? AND job_id = ?",
            (discord_user_id, job_id),
        ).fetchone()
        return row["status"] if row else None

    def users_settled_on(self, job_id: str) -> set[int]:
        """Users who have applied or explicitly skipped, and so need no nudge."""
        rows = self._db.execute(
            "SELECT discord_user_id FROM user_job_status WHERE job_id = ?", (job_id,)
        ).fetchall()
        return {row["discord_user_id"] for row in rows}

    def applied_counts(self, job_id: str) -> tuple[int, int]:
        """(applied, skipped) totals, for the footer of the job embed."""
        rows = self._db.execute(
            "SELECT status, COUNT(*) AS total FROM user_job_status WHERE job_id = ? GROUP BY status",
            (job_id,),
        ).fetchall()
        counts = {row["status"]: row["total"] for row in rows}
        return counts.get("applied", 0), counts.get("skipped", 0)

    # -- rotating secrets ---------------------------------------------------

    def get_meta(self, key: str) -> str | None:
        row = self._db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def delete_meta(self, key: str) -> None:
        self._db.execute("DELETE FROM meta WHERE key = ?", (key,))
        self._db.commit()

    def set_meta(self, key: str, value: str) -> None:
        self._db.execute(
            """
            INSERT INTO meta (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, value),
        )
        self._db.commit()
