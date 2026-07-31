"""Reads job postings and application status from RecruitSage.

Queries mirror the ones the portal's own web app issues, so row-level security
returns exactly what the signed-in student would see in the browser -- no more.

Every table, column and embedded relation used here was verified against the
live API: PostgREST resolves those before evaluating RLS, so a wrong name fails
with PGRST200/42703 rather than the 42501 an unauthorised-but-valid query gives.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from .auth import SupabaseSession
from .models import Job, build_job, matches_batch

log = logging.getLogger(__name__)

# The same nested select the portal's job list uses.
JOB_SELECT = (
    "*,companies(*),job_salaries(*),job_eligibilities(*),job_availabilities(*)"
)


class PortalError(RuntimeError):
    """A portal request failed in a way retrying will not fix."""


class PortalClient:
    def __init__(self, api_url: str, session: SupabaseSession, client: httpx.AsyncClient):
        self._rest = f"{api_url.rstrip('/')}/rest/v1"
        self._session = session
        self._client = client
        self._student_id: str | None = None

    async def _get(self, path: str, params: dict[str, str]) -> list[dict[str, Any]]:
        response = await self._client.get(
            f"{self._rest}/{path}", params=params, headers=await self._session.headers()
        )
        if response.status_code == 401:
            raise PortalError(f"Portal rejected the session while reading {path}.")
        if response.status_code >= 400:
            raise PortalError(
                f"Portal returned {response.status_code} for {path}: {response.text[:300]}"
            )
        payload = response.json()
        return payload if isinstance(payload, list) else [payload]

    async def student_id(self, email: str) -> str:
        """The `students.id` for the signed-in account, looked up once.

        This is a different identifier from the auth user id, and the
        applications table keys off this one.
        """
        if self._student_id is not None:
            return self._student_id

        rows = await self._get(
            "students", {"select": "id,email", "email": f"eq.{email}", "limit": "1"}
        )
        if not rows:
            raise PortalError(
                f"No student record found for {email}. Check PORTAL_EMAIL matches the "
                "account you signed in with."
            )
        self._student_id = str(rows[0]["id"])
        return self._student_id

    async def fetch_jobs(self, target_batch: str) -> list[Job]:
        """Every visible posting open to `target_batch`."""
        rows = await self._get("jobs_posted", {"select": JOB_SELECT})
        jobs = [build_job(row) for row in rows]
        relevant = [job for job in jobs if matches_batch(job, target_batch)]
        log.info(
            "Fetched %d postings, %d relevant to batch %s",
            len(jobs),
            len(relevant),
            target_batch,
        )
        return relevant

    async def fetch_applied_job_ids(self, email: str) -> set[str]:
        """Job ids this account has already applied to.

        This is what lets the bot stop nudging without anyone pressing a button.
        """
        student_id = await self.student_id(email)
        rows = await self._get(
            "applications",
            {"select": "job_id,status", "student_id": f"eq.{student_id}"},
        )
        return {str(row["job_id"]) for row in rows if row.get("job_id")}
