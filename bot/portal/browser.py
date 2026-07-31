"""Request headers matching what the portal's own web app sends.

Values were read off the deployed bundle rather than invented: the SPA runs
supabase-js 2.57.4, which sets `X-Client-Info: supabase-js-web/<version>` when
`document` is defined. The Sec-Fetch-* and Origin values are what a browser
attaches to a cross-subdomain XHR from recruit.thapar.edu to its API host.

CHROME_VERSION is the one value with a shelf life. A browser string that stays
frozen while real Chrome moves on becomes conspicuous over months, so bump it
occasionally to whatever your own browser reports at
chrome://version, and keep SUPABASE_JS_VERSION in step with the portal's bundle
if they upgrade it.
"""

from __future__ import annotations

CHROME_VERSION = "139"
SUPABASE_JS_VERSION = "2.57.4"

PORTAL_ORIGIN = "https://recruit.thapar.edu"


def browser_headers() -> dict[str, str]:
    return {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            f"(KHTML, like Gecko) Chrome/{CHROME_VERSION}.0.0.0 Safari/537.36"
        ),
        "Accept": "*/*",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate, br, zstd",
        "X-Client-Info": f"supabase-js-web/{SUPABASE_JS_VERSION}",
        "Origin": PORTAL_ORIGIN,
        "Referer": f"{PORTAL_ORIGIN}/",
        # api.recruit.thapar.edu and recruit.thapar.edu share a registrable
        # domain, so a real browser reports same-site rather than cross-site.
        "Sec-Fetch-Site": "same-site",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Dest": "empty",
        "Sec-Ch-Ua": (
            f'"Chromium";v="{CHROME_VERSION}", "Not;A=Brand";v="24", '
            f'"Google Chrome";v="{CHROME_VERSION}"'
        ),
        "Sec-Ch-Ua-Mobile": "?0",
        "Sec-Ch-Ua-Platform": '"Windows"',
    }
