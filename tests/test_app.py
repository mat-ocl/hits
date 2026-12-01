from __future__ import annotations
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from starlette.datastructures import Headers
from app import badge, config, database, icons, tracker, version
from app.routes import (
    favicon,
    health_check,
    robots_txt,
    root_landing,
    route_handler,
)


class FakePipeline:
    def __init__(self, store: FakeRedis):
        self.store = store
        self.ops = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def incr(self, key: str):
        self.ops.append(("incr", key))

    def hincrby(self, key: str, field: str, amount: int):
        self.ops.append(("hincrby", key, field, amount))

    def expire(self, key: str, seconds: int):
        self.ops.append(("expire", key))

    async def execute(self):
        results = []
        for op in self.ops:
            if op[0] == "incr":
                _, key = op
                self.store.kv[key] = str(int(self.store.kv.get(key, "0")) + 1)
                results.append(int(self.store.kv[key]))
            elif op[0] == "hincrby":
                _, key, field, amount = op
                h = self.store.hashes.setdefault(key, {})
                h[field] = str(int(h.get(field, "0")) + amount)
                results.append(int(h[field]))
            else:
                results.append(True)
        self.ops.clear()
        return results


class FakeRedis:
    def __init__(self):
        self.kv: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}

    async def ping(self):
        return True

    async def get(self, key: str) -> str | None:
        return self.kv.get(key)

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False) -> bool:
        if nx and key in self.kv:
            return False
        self.kv[key] = value
        return True

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    async def hget(self, key: str, field: str) -> str | None:
        return self.hashes.get(key, {}).get(field)

    async def hmget(self, key: str, fields: list[str]) -> list[str | None]:
        h = self.hashes.get(key, {})
        return [h.get(f) for f in fields]

    def pipeline(self, transaction: bool = True) -> FakePipeline:
        return FakePipeline(self)

    async def exists(self, key: str) -> int:
        return int(key in self.kv or key in self.hashes)


class DummyHttpResponse:
    def __init__(self, status_code: int, payload: dict | None = None, text: str = ""):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text

    def json(self) -> dict:
        return self._payload


class DummyHttpClient:
    def __init__(self, response: DummyHttpResponse):
        self.response = response

    async def get(self, url: str, headers: dict | None = None, timeout: float | None = None) -> DummyHttpResponse:
        return self.response


class DummyClient:
    def __init__(self, host: str = "203.0.113.10"):
        self.host = host


class DummyRequest:
    def __init__(
        self,
        query_params: dict[str, str] | None = None,
        host: str = "203.0.113.10",
        method: str = "GET",
        headers: list[tuple[str, str]] | dict[str, str] | None = None,
    ):
        self.query_params = query_params or {}
        self.client = DummyClient(host)
        self.method = method
        if isinstance(headers, list):
            self.headers = Headers(raw=[(k.lower().encode(), v.encode()) for k, v in headers])
        else:
            self.headers = Headers(headers or {})


class TestHitsApp(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.fake_redis = FakeRedis()
        database.redis_client = self.fake_redis
        database.http_client = None
        icons.MEMORY_ICON_CACHE.clear()
        config.ALLOWED_DOMAINS = ["*"]

    async def _get(
        self,
        path: str,
        request: DummyRequest | None = None,
        host: str = "203.0.113.10",
        ua: str = "Mozilla/5.0",
        period: str = "all",
        link: str | None = None,
        purpose: str | None = None,
        sec_purpose: str | None = None,
        logo: str | None = None,
    ):
        return await route_handler(
            path=path,
            request=request or DummyRequest(host=host),
            period=period,
            style="flat",
            label=None,
            color="4c1",
            label_color="555",
            logo_color="fff",
            logo=logo,
            link=link,
            user_agent=ua,
            purpose=purpose,
            sec_purpose=sec_purpose,
        )

    def test_badge_styles_and_dimensions(self):
        styles = ["flat", "flat-square", "plastic", "for-the-badge", "social"]
        rendered = {s: badge.build_badge_svg("hits", 123, style=s) for s in styles}
        self.assertEqual(len(set(rendered.values())), 5)
        self.assertIn('height="28"', rendered["for-the-badge"])
        self.assertIn("HITS", rendered["for-the-badge"])
        self.assertIn('linearGradient id="p"', rendered["plastic"])
        self.assertIn('stroke="#d5d5d5"', rendered["social"])
        self.assertNotIn("<mask", rendered["flat-square"])
        for svg in rendered.values():
            ET.fromstring(svg)

    def test_badge_xss_and_xml_control_sanitization(self):
        svg = badge.build_badge_svg(
            label='<script>alert("xss")</script>\x00\x07',
            count=7,
            color='" onload="alert(1)',
            label_color="javascript:alert(1)",
            link_url='https://example.com/?a="><script>',
        )
        ET.fromstring(svg)
        self.assertNotIn("<script>", svg)
        self.assertIn("&lt;script&gt;", svg)
        self.assertNotIn('onload="alert(1)"', svg)
        self.assertIn('fill="#4c1"', svg)
        self.assertIn('fill="#555"', svg)

    def test_domain_allowlist_and_path_validation(self):
        config.ALLOWED_DOMAINS = ["example.com", "*.blog.org"]
        self.assertTrue(config.is_domain_allowed("example.com/page"))
        self.assertFalse(config.is_domain_allowed("evil.com/page"))
        self.assertTrue(config.is_domain_allowed("blog.org/post"))
        self.assertTrue(config.is_domain_allowed("dev.blog.org/post"))
        self.assertFalse(config.is_domain_allowed("myblog.org/post"))

        for bad in ("..com", "...blog.org/p", "-bad.com", "example.com/..", "example.com/a/../b", "example.com/."):
            self.assertIsNone(config.VALID_PATH_PATTERN.match(bad), bad)
        for good in ("example.com", "a.io", "sub.example.com/v1..2/.well-known/page"):
            self.assertIsNotNone(config.VALID_PATH_PATTERN.match(good), good)

    async def test_icon_fetch_caching_and_error_handling(self):
        self.assertIsNone(await icons.get_icon_path("../../../etc"))

        # Successful 200 fetch extracts path and caches in memory + Redis
        database.http_client = DummyHttpClient(DummyHttpResponse(200, text='<svg><path d="M1 2L3 4"/></svg>'))
        self.assertEqual(await icons.get_icon_path("Git-Hub", "198.51.100.1"), "M1 2L3 4")
        self.assertEqual(self.fake_redis.kv.get("icon:github"), "M1 2L3 4")
        self.assertEqual(icons.MEMORY_ICON_CACHE.get("github"), "M1 2L3 4")

        # 404 is cached in Redis only (not memory), so expiry recovers without a restart
        database.http_client = DummyHttpClient(DummyHttpResponse(404))
        self.assertIsNone(await icons.get_icon_path("future-icon", "198.51.100.2"))
        self.assertNotIn("futureicon", icons.MEMORY_ICON_CACHE)
        self.assertEqual(self.fake_redis.kv.get("icon:futureicon"), icons.NEGATIVE_CACHE_SENTINEL)
        self.fake_redis.kv.pop("icon:futureicon")
        database.http_client = DummyHttpClient(DummyHttpResponse(200, text='<svg><path d="M9 9"/></svg>'))
        self.assertEqual(await icons.get_icon_path("future-icon", "198.51.100.2"), "M9 9")

        # Network timeouts also write a short negative cache in Redis
        class TimeoutClient:
            async def get(self, url, headers=None, timeout=None):
                raise TimeoutError("cdn hung")

        database.http_client = TimeoutClient()
        self.assertIsNone(await icons.get_icon_path("slow-icon", "198.51.100.3"))
        self.assertEqual(self.fake_redis.kv.get("icon:slowicon"), icons.NEGATIVE_CACHE_SENTINEL)

    async def test_system_routes(self):
        root_resp = await root_landing()
        self.assertEqual(root_resp.status_code, 200)
        self.assertIn(b"hits", root_resp.body)

        health_resp = await health_check()
        self.assertEqual(health_resp, {"status": "ok"})

        robots_resp = await robots_txt()
        self.assertEqual(robots_resp.status_code, 200)
        self.assertIn(b"Disallow: /", robots_resp.body)

        fav_resp = await favicon()
        self.assertEqual(fav_resp.status_code, 204)

    async def test_tracking_deduplication_and_filters(self):
        # 1. First visit increments counter
        resp1 = await self._get("example.com/home.svg", host="198.51.100.7")
        self.assertEqual(resp1.status_code, 200)
        self.assertEqual(self.fake_redis.kv.get("hits:example.com/home"), "1")

        # 2. Duplicate visit from same IP is deduplicated
        await self._get("example.com/home.svg", host="198.51.100.7")
        self.assertEqual(self.fake_redis.kv.get("hits:example.com/home"), "1")

        # 3. Bot User-Agent is ignored even from a distinct IP
        await self._get(
            "example.com/home.svg",
            host="198.51.100.99",
            ua="Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
        )
        self.assertEqual(self.fake_redis.kv.get("hits:example.com/home"), "1")

        # 4. Oversized User-Agent (>512 chars) is ignored without hitting slow regex
        await self._get("example.com/home.svg", host="198.51.100.98", ua="Mozilla/5.0 " + "a" * 600)
        self.assertEqual(self.fake_redis.kv.get("hits:example.com/home"), "1")

        # 5. Prefetch & Speculation Rules prerender headers are ignored from distinct IPs
        await self._get("example.com/home.svg", host="198.51.100.100", purpose="Prefetch")
        await self._get("example.com/home.svg", host="198.51.100.101", sec_purpose="prefetch;prerender")
        await self._get("example.com/home.svg", host="198.51.100.102", sec_purpose="prefetch;anonymous-client-ip")
        self.assertEqual(self.fake_redis.kv.get("hits:example.com/home"), "1")

        # 6. Sanity check: a distinct human IP DOES increment (proves steps 3-5 weren't hidden by dedupe)
        await self._get("example.com/home.svg", host="198.51.100.103")
        self.assertEqual(self.fake_redis.kv.get("hits:example.com/home"), "2")

    async def test_pixel_json_and_dashboard_endpoints(self):
        png_resp = await self._get("example.com/home.png", request=DummyRequest(query_params={"preview": ""}))
        self.assertEqual(png_resp.media_type, "image/png")
        self.assertTrue(png_resp.body.startswith(b"\x89PNG"))

        await self._get("example.com/home.gif", host="198.51.100.20")
        json_resp = await self._get("example.com/home.json", request=DummyRequest(query_params={"preview": ""}))
        self.assertEqual(json_resp.status_code, 200)
        import json
        payload = json.loads(json_resp.body)
        self.assertEqual(payload["page"], "example.com/home")
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["today"], 1)
        self.assertTrue(all(isinstance(v, int) for v in payload["daily"].values()))

        dash_resp = await self._get("example.com/home")
        self.assertEqual(dash_resp.status_code, 200)
        self.assertIn(b"badgeBuilderForm", dash_resp.body)
        self.assertIn(b"typeof Chart !== 'undefined'", dash_resp.body)

    async def test_extension_normalization_and_preview_flags(self):
        # Uppercase extension and trailing slash still return SVG
        for p in ("example.com/blog.SVG", "example.com/blog.svg/"):
            r = await self._get(p, request=DummyRequest(query_params={"preview": ""}))
            self.assertEqual(r.media_type, "image/svg+xml", p)

        # Double extension strips only the single trailing endpoint extension
        await self._get("example.com/report.json.svg", host="198.51.100.30")
        self.assertEqual(self.fake_redis.kv.get("hits:example.com/report.json"), "1")
        self.assertIsNone(self.fake_redis.kv.get("hits:example.com/report"))

        # ?preview=false and ?no_count=0 count hits, unlike bare ?preview
        await self._get("example.com/flags.svg", request=DummyRequest(query_params={"preview": "false"}, host="198.51.100.31"))
        await self._get("example.com/flags.svg", request=DummyRequest(query_params={"no_count": "0"}, host="198.51.100.32"))
        await self._get("example.com/flags.svg", request=DummyRequest(query_params={"preview": ""}, host="198.51.100.33"))
        self.assertEqual(self.fake_redis.kv.get("hits:example.com/flags"), "2")

    async def test_version_check_and_failure_backoff(self):
        database.http_client = DummyHttpClient(DummyHttpResponse(200, {"tag_name": "v9.9.9"}))
        info = await version.check_for_updates()
        self.assertTrue(info["has_update"])
        self.assertEqual(info["latest"], "9.9.9")

        self.fake_redis.kv.clear()
        database.http_client = DummyHttpClient(DummyHttpResponse(404))
        info_fail = await version.check_for_updates()
        self.assertFalse(info_fail["has_update"])
        self.assertEqual(self.fake_redis.kv.get("system:latest_version"), info_fail["current"])

    async def test_zero_dedupe_and_xff_spoof_resistance(self):
        orig_trust = tracker.TRUST_PROXY_HEADERS
        orig_hops = tracker.TRUSTED_PROXY_HOPS
        tracker.TRUST_PROXY_HEADERS = True
        try:
            # Spoofing leftmost X-Forwarded-For does not bypass deduplication when rightmost IP is unchanged
            r1 = DummyRequest(headers={"x-forwarded-for": "1.1.1.1, 198.51.100.5"})
            r2 = DummyRequest(headers={"x-forwarded-for": "2.2.2.2, 198.51.100.5"})
            await tracker.record_visit("example.com/p", r1, "Mozilla/5.0", None, None)
            await tracker.record_visit("example.com/p", r2, "Mozilla/5.0", None, None)
            self.assertEqual(self.fake_redis.kv.get("hits:example.com/p"), "1")

            # Multiple X-Forwarded-For header lines (RFC 9110) use the proxy's rightmost header
            m1 = DummyRequest(headers=[("x-forwarded-for", "1.1.1.1"), ("x-forwarded-for", "198.51.100.5")])
            m2 = DummyRequest(headers=[("x-forwarded-for", "2.2.2.2"), ("x-forwarded-for", "198.51.100.5")])
            self.assertEqual(tracker.get_client_ip(m1), "198.51.100.5")
            await tracker.record_visit("example.com/p", m2, "Mozilla/5.0", None, None)
            self.assertEqual(self.fake_redis.kv.get("hits:example.com/p"), "1")

            # Trailing comma / whitespace XFF ignores blank entries or falls back to peer host
            self.assertEqual(tracker.get_client_ip(DummyRequest(headers={"x-forwarded-for": "198.51.100.5, "})), "198.51.100.5")
            self.assertEqual(tracker.get_client_ip(DummyRequest(host="203.0.113.9", headers={"x-forwarded-for": "   "})), "203.0.113.9")

            # Two proxies (e.g. Cloudflare + nginx): the client is 2 entries from the right
            tracker.TRUSTED_PROXY_HOPS = 2
            req_2hop = DummyRequest(headers={"x-forwarded-for": "1.1.1.1, 198.51.100.5, 10.0.0.1"})
            self.assertEqual(tracker.get_client_ip(req_2hop), "198.51.100.5")
            self.assertEqual(tracker.get_client_ip(DummyRequest(headers={"x-forwarded-for": "198.51.100.5"})), "198.51.100.5")
        finally:
            tracker.TRUSTED_PROXY_HOPS = orig_hops
            tracker.TRUST_PROXY_HEADERS = orig_trust

        # DEDUPE_WINDOW_SECONDS=0 counts every visit without error
        orig_window = tracker.DEDUPE_WINDOW_SECONDS
        try:
            tracker.DEDUPE_WINDOW_SECONDS = 0
            await tracker.record_visit("example.com/p", DummyRequest(), "Mozilla/5.0", None, None)
            self.assertEqual(self.fake_redis.kv.get("hits:example.com/p"), "2")
        finally:
            tracker.DEDUPE_WINDOW_SECONDS = orig_window

    async def test_page_key_case_head_and_empty_ua(self):
        await self._get("Example.com/Home.gif", host="198.51.100.10")
        self.assertEqual(self.fake_redis.kv.get("hits:example.com/home"), "1")
        # HEAD (monitors) and empty User-Agent (scripts) are not counted even from distinct IPs
        await self._get("example.com/home.gif", DummyRequest(method="HEAD", host="198.51.100.11"))
        await self._get("example.com/home.gif", host="198.51.100.12", ua="")
        self.assertEqual(self.fake_redis.kv.get("hits:example.com/home"), "1")

    async def test_new_page_limit_per_ip(self):
        orig = (tracker.NEW_PAGES_PER_MINUTE, tracker.DEDUPE_WINDOW_SECONDS)
        try:
            tracker.NEW_PAGES_PER_MINUTE, tracker.DEDUPE_WINDOW_SECONDS = 2, 0
            for i in range(5):
                await self._get(f"example.com/new{i}.gif", host="198.51.100.9")
            self.assertEqual(len([k for k in self.fake_redis.kv if k.startswith("hits:")]), 2)
            # existing pages keep counting from the same IP
            for _ in range(5):
                await self._get("example.com/new0.gif", host="198.51.100.9")
            self.assertEqual(self.fake_redis.kv.get("hits:example.com/new0"), "6")
        finally:
            tracker.NEW_PAGES_PER_MINUTE, tracker.DEDUPE_WINDOW_SECONDS = orig

    async def test_period_windows_and_json_daily_ints(self):
        today = datetime.now(timezone.utc).date()
        day = lambda n: (today - timedelta(days=n)).strftime("%Y-%m-%d")
        self.fake_redis.hashes["hits:example.com/p:daily"] = {day(0): "1", day(3): "2", day(10): "4", day(40): "8"}
        self.fake_redis.kv["hits:example.com/p"] = "15"
        for period, expected in (("today", 1), ("Today", 1), ("7d", 3), ("7D", 3), ("30d", 7), ("all", 15)):
            _, count = await tracker.calculate_period_hits("example.com/p", period)
            self.assertEqual(count, expected, period)
        stats = await tracker.get_page_stats("example.com/p")
        self.assertEqual((stats["today"], stats["weekly"], stats["monthly"]), (1, 3, 7))
        self.assertTrue(all(isinstance(v, int) for v in stats["daily"].values()))

    async def test_github_camo_counts_and_link_param(self):
        await self._get("example.com/readme.svg", ua="github-camo (876de43e)")
        self.assertEqual(self.fake_redis.kv.get("hits:example.com/readme"), "1")
        for value, linked in (("", True), ("true", True), ("false", False), ("0", False)):
            resp = await self._get(
                "example.com/readme.svg",
                request=DummyRequest(query_params={"preview": ""}),
                link=value,
            )
            self.assertEqual(b"<a href" in resp.body, linked, value)

    async def test_redis_outage_fallbacks(self):
        class DownRedis(FakeRedis):
            async def get(self, key):
                raise ConnectionError("redis down")

            async def hgetall(self, key):
                raise ConnectionError("redis down")

            async def exists(self, key):
                raise ConnectionError("redis down")

        database.redis_client = DownRedis()
        self.assertEqual((await root_landing()).status_code, 200)
        self.assertEqual((await self._get("example.com/x.gif")).status_code, 200)
        svg_resp = await self._get("example.com/x.svg")
        self.assertEqual(svg_resp.status_code, 200)
        self.assertEqual(svg_resp.media_type, "image/svg+xml")
        self.assertIn(b">?<", svg_resp.body)
        self.assertEqual((await self._get("example.com/x.json")).status_code, 503)
        self.assertEqual((await self._get("example.com/x")).status_code, 503)

    async def test_icon_fetch_limit_and_head_skips_fetch(self):
        calls = []

        class CountingClient:
            async def get(self, url, headers=None, timeout=None):
                calls.append(url)
                return DummyHttpResponse(404)

        database.http_client = CountingClient()
        # HEAD on .svg?logo=... skips outbound icon fetch
        await self._get("example.com/h.svg", request=DummyRequest(method="HEAD"), logo="headlogo")
        self.assertEqual(len(calls), 0)

        orig = icons.NEW_PAGES_PER_MINUTE
        try:
            icons.NEW_PAGES_PER_MINUTE = 1
            await icons.get_icon_path("randomone", "198.51.100.3")
            await icons.get_icon_path("randomtwo", "198.51.100.3")
            self.assertEqual(len(calls), 1)
        finally:
            icons.NEW_PAGES_PER_MINUTE = orig

    async def test_head_on_fixed_routes(self):
        from fastapi.testclient import TestClient
        from app.routes import app
        client = TestClient(app)
        for path in ("/", "/robots.txt", "/favicon.ico", "/health"):
            self.assertIn(client.head(path).status_code, (200, 204), path)

    def test_cjk_label_width(self):
        self.assertEqual(badge.estimate_text_width("訪問"), badge.estimate_text_width("abcd"))

    def test_social_badge_is_light(self):
        for lc in ("fff", "white"):
            svg = badge.build_badge_svg("hits", 5, style="social", icon_path_d="M0 0h24v24H0z", logo_color=lc)
            self.assertNotIn('fill="#555"', svg)
            self.assertIn('fill="#fcfcfc"', svg)
            self.assertIn('fill="#333"', svg)

    def test_version_ordering(self):
        self.assertLess(version._ver_key("0.1.9-dev"), version._ver_key("0.1.9"))
        self.assertLess(version._ver_key("0.1.9"), version._ver_key("v0.1.10"))
        self.assertLess(version._ver_key("0.1.0-dev"), version._ver_key("0.1.8"))


if __name__ == "__main__":
    unittest.main()
