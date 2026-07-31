"""Checks the portal requests carry the headers the portal's own app sends.

These assert against the request httpx actually builds, not against the dict in
isolation, so a client constructed without the headers fails here.
"""

import httpx
import pytest

from bot.portal.browser import SUPABASE_JS_VERSION, browser_headers


@pytest.fixture
def built_request() -> httpx.Request:
    client = httpx.Client(headers=browser_headers())
    return client.build_request("GET", "https://api.recruit.thapar.edu/rest/v1/jobs_posted")


class TestOutgoingHeaders:
    def test_identifies_as_chrome_not_a_python_client(self, built_request):
        agent = built_request.headers["User-Agent"]
        assert agent.startswith("Mozilla/5.0")
        assert "httpx" not in agent.lower()
        assert "python" not in agent.lower()

    def test_carries_the_supabase_client_header_the_spa_sends(self, built_request):
        assert built_request.headers["X-Client-Info"] == f"supabase-js-web/{SUPABASE_JS_VERSION}"

    def test_origin_and_referer_point_at_the_portal(self, built_request):
        assert built_request.headers["Origin"] == "https://recruit.thapar.edu"
        assert built_request.headers["Referer"] == "https://recruit.thapar.edu/"

    def test_fetch_metadata_matches_a_cross_subdomain_xhr(self, built_request):
        # recruit.thapar.edu -> api.recruit.thapar.edu is same-site, not cross-site.
        assert built_request.headers["Sec-Fetch-Site"] == "same-site"
        assert built_request.headers["Sec-Fetch-Mode"] == "cors"
        assert built_request.headers["Sec-Fetch-Dest"] == "empty"

    def test_client_hints_are_internally_consistent(self, built_request):
        version = browser_headers()["Sec-Ch-Ua-Platform"]
        assert version == '"Windows"'
        assert "Windows NT" in built_request.headers["User-Agent"]
        # The Chrome major version must agree across UA and client hints,
        # since a mismatch is more conspicuous than either value alone.
        major = built_request.headers["User-Agent"].split("Chrome/")[1].split(".")[0]
        assert f'"Google Chrome";v="{major}"' in built_request.headers["Sec-Ch-Ua"]

    def test_auth_headers_still_win_when_set_per_request(self):
        """Per-request apikey/Authorization must not be lost to client defaults."""
        client = httpx.Client(headers=browser_headers())
        request = client.build_request(
            "POST",
            "https://api.recruit.thapar.edu/auth/v1/token",
            headers={"apikey": "anon", "Content-Type": "application/json"},
        )
        assert request.headers["apikey"] == "anon"
        assert request.headers["Content-Type"] == "application/json"
        assert request.headers["User-Agent"].startswith("Mozilla/5.0")
