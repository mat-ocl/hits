import re
from app import database
from app.config import NEW_PAGES_PER_MINUTE
from app.tracker import over_limit

MAX_MEMORY_CACHE_SIZE = 512
NEGATIVE_CACHE_SENTINEL = "__NONE__"
MEMORY_ICON_CACHE: dict[str, str] = {}
PATH_REGEX = re.compile(r'<path[^>]*d="([^"]+)"', re.IGNORECASE)
SLUG_CLEAN_REGEX = re.compile(r"[^a-z0-9]")


def _cache_in_memory(slug: str, value: str) -> None:
    if len(MEMORY_ICON_CACHE) >= MAX_MEMORY_CACHE_SIZE and slug not in MEMORY_ICON_CACHE:
        oldest_key = next(iter(MEMORY_ICON_CACHE))
        MEMORY_ICON_CACHE.pop(oldest_key, None)
    MEMORY_ICON_CACHE[slug] = value


async def get_icon_path(logo_name: str, client_ip: str = "unknown") -> str | None:
    raw_slug = logo_name.lower().strip().replace(" ", "").replace("-", "").replace(".", "dot")
    slug = SLUG_CLEAN_REGEX.sub("", raw_slug)[:64]
    if not slug:
        return None

    if slug in MEMORY_ICON_CACHE:
        return MEMORY_ICON_CACHE[slug]

    redis_key = f"icon:{slug}"
    try:
        cached_d = await database.redis_client.get(redis_key)
        if cached_d:
            if cached_d == NEGATIVE_CACHE_SENTINEL:
                return None
            _cache_in_memory(slug, cached_d)
            return cached_d

        if not database.http_client:
            return None
        # Same per-IP budget as new pages, so random logo names cannot turn us into a CDN hammer.
        if await over_limit(client_ip, "icon", NEW_PAGES_PER_MINUTE):
            return None

        status_code = 0
        try:
            url = f"https://cdn.jsdelivr.net/npm/simple-icons@v16/icons/{slug}.svg"
            resp = await database.http_client.get(url)
            status_code = resp.status_code
            if status_code == 200:
                match = PATH_REGEX.search(resp.text)
                if match:
                    path_d = match.group(1)
                    _cache_in_memory(slug, path_d)
                    await database.redis_client.set(redis_key, path_d, ex=2592000)
                    return path_d
        except Exception:
            pass
        # Negative cache lives in Redis only (with TTL) so 404s expire and cannot evict real icons from memory.
        ttl = 3600 if status_code == 404 else 60
        await database.redis_client.set(redis_key, NEGATIVE_CACHE_SENTINEL, ex=ttl)
    except Exception:
        pass
    return None
