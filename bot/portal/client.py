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
from .models import Job, build_job, is_open, matches_batch

log = logging.getLogger(__name__)

# The same nested select the portal's job list uses.
JOB_SELECT = (
    "*,companies(*),job_salaries(*),job_eligibilities(*),job_availabilities(*),"
    "job_jd_files(file_path,ordinal,mime_type)"
)


class PortalError(RuntimeError):
    """A portal request failed in a way retrying will not fix."""


class PortalClient:
    def __init__(self, api_url: str, session: SupabaseSession, client: httpx.AsyncClient):
        self._rest = f"{api_url.rstrip('/')}/rest/v1"
        self._session = session
        self._client = client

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

    async def fetch_batch(self, target_batch: str) -> list[Job]:
        """Every posting open to `target_batch`, closed ones included.

        The one place the portal is read for postings. The poller keeps the whole
        result for statistics and filters it down for alerts, so no command ever
        needs a request of its own.
        """
        rows = await self._get("jobs_posted", {"select": JOB_SELECT})
        jobs = [build_job(row) for row in rows]
        relevant = [job for job in jobs if matches_batch(job, target_batch)]
        log.info("Fetched %d postings: %d for batch %s", len(jobs), len(relevant), target_batch)
        return relevant

    async def fetch_jobs(self, target_batch: str) -> list[Job]:
        """Postings for `target_batch` whose deadline has not passed.

        The portal keeps closed postings in the table indefinitely, so without
        the deadline filter every listing fills up with openings from months ago
        and buries the handful that can still be applied to.
        """
        return [job for job in await self.fetch_batch(target_batch) if is_open(job)]
