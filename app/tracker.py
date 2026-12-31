import hashlib
import time
from datetime import datetime, timezone, timedelta
from fastapi import Request
from crawlerdetect import CrawlerDetect
from app import database
from app.config import DEDUPE_WINDOW_SECONDS, HASH_SALT, NEW_PAGES_PER_MINUTE, TRUST_PROXY_HEADERS, TRUSTED_PROXY_HOPS

crawler_detect = CrawlerDetect()


def get_client_ip(request: Request) -> str:
    if TRUST_PROXY_HEADERS:
        # Join all X-Forwarded-For lines (RFC 9110) so a proxy adding a second header cannot be shadowed.
        raw = ",".join(request.headers.getlist("x-forwarded-for"))
        hops = [h.strip() for h in raw.split(",") if h.strip()]
        if hops:
            # Each trusted proxy appends one entry, so the client is that many entries from the right.
            return hops[-min(TRUSTED_PROXY_HOPS, len(hops))]
    return request.client.host if request.client else "unknown"


async def over_limit(client_ip: str, kind: str, limit: int) -> bool:
    if limit <= 0:
        return False
    ip_hash = hashlib.sha256(f"{HASH_SALT}:{client_ip}".encode()).hexdigest()[:16]
    key = f"rate:{kind}:{ip_hash}:{int(time.time() // 60)}"
    async with database.redis_client.pipeline(transaction=True) as pipe:
        pipe.incr(key)
        pipe.expire(key, 60)
        used, _ = await pipe.execute()
    return used > limit


async def record_visit(
    page_key: str,
    request: Request,
    user_agent: str,
    purpose: str | None,
    sec_purpose: str | None,
):
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    purpose_l = (purpose or "").lower()
    sec_purpose_l = (sec_purpose or "").lower()
    is_prefetch = "prefetch" in purpose_l or "prefetch" in sec_purpose_l or "prerender" in sec_purpose_l
    # Empty or >512-char User-Agents are scripts (and capping length prevents O(n^2) regex stalls).
    # crawlerdetect flags GitHub's image proxy, but it fetches badges for real README readers.
    is_bot = (
        not user_agent
        or len(user_agent) > 512
        or (not user_agent.startswith("github-camo") and crawler_detect.isCrawler(user_agent))
    )

    if is_bot or is_prefetch:
        return

    client_ip = get_client_ip(request)
    counter_key = f"hits:{page_key}"
    daily_key = f"hits:{page_key}:daily"

    # Only creating a new page is limited: shared IPs (e.g. GitHub's image proxy) keep counting existing pages freely.
    if not await database.redis_client.exists(counter_key) and await over_limit(client_ip, "page", NEW_PAGES_PER_MINUTE):
        return

    visitor_hash = hashlib.sha256(
        f"{HASH_SALT}:{today_str}:{client_ip}:{page_key}".encode()
    ).hexdigest()
    dedupe_key = f"seen:{visitor_hash}"

    was_set = (
        await database.redis_client.set(dedupe_key, "1", ex=DEDUPE_WINDOW_SECONDS, nx=True)
        if DEDUPE_WINDOW_SECONDS > 0
        else True
    )
    if was_set:
        async with database.redis_client.pipeline(transaction=True) as pipe:
            pipe.incr(counter_key)
            pipe.hincrby(daily_key, today_str, 1)
            await pipe.execute()


def calculate_time_windows(daily_data: dict[str, int]) -> dict:
    today = datetime.now(timezone.utc).date()
    past_30 = [(today - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(29, -1, -1)]
    chart_values = [daily_data.get(d, 0) for d in past_30]

    return {
        "today": chart_values[-1],
        "weekly": sum(chart_values[-7:]),
        "monthly": sum(chart_values),
        "chart_labels": past_30,
        "chart_values": chart_values,
    }


async def get_page_stats(page_key: str) -> dict:
    total = int(await database.redis_client.get(f"hits:{page_key}") or 0)
    raw_daily = await database.redis_client.hgetall(f"hits:{page_key}:daily")
    daily_data = {k: int(v) for k, v in raw_daily.items()}
    return {"total": total, "daily": daily_data, **calculate_time_windows(daily_data)}


async def calculate_period_hits(page_key: str, period: str) -> tuple[str, int]:
    period = period.strip().lower()
    today = datetime.now(timezone.utc).date()
    daily_key = f"hits:{page_key}:daily"

    if period == "today":
        val = await database.redis_client.hget(daily_key, today.strftime("%Y-%m-%d"))
        return "today", int(val or 0)

    if period in ("7d", "weekly"):
        keys = [(today - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7)]
        vals = await database.redis_client.hmget(daily_key, keys)
        return "7d", sum(int(v or 0) for v in vals)

    if period in ("30d", "monthly"):
        keys = [(today - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(30)]
        vals = await database.redis_client.hmget(daily_key, keys)
        return "30d", sum(int(v or 0) for v in vals)

    return "hits", int(await database.redis_client.get(f"hits:{page_key}") or 0)
