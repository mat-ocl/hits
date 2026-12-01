# hits

Lightweight, self-hosted website visitor & hit counter service built with **FastAPI** and **Redis**.

Generate customizable shields.io-style SVG badges, 1×1 tracking pixels, JSON analytics API responses, and an interactive dark-mode analytics dashboard for any domain or page.

---

## Features

- **5 Badge Styles:** `flat`, `flat-square`, `plastic`, `for-the-badge`, and `social`
- **Simple Icons Support:** Embed any [Simple Icons](https://simpleicons.org/) logo via `?logo=github` (cached in Redis & memory)
- **Time-Window Metrics:** Display `all`-time, `today`, `7d` (weekly), or `30d` (monthly) hit counts (days roll over at 00:00 UTC)
- **Bot & Prefetch Filtering:** Automatically ignores crawlers (`crawlerdetect`), empty or oversized (>512-char) `User-Agent` headers, and browser `Purpose` / `Sec-Purpose` prefetch and prerender requests. GitHub's image proxy (Camo) is counted; since it hides reader IPs, README views behind one Camo IP are de-duplicated together
- **Privacy-Preserving Deduplication:** Salted, daily-rotating SHA-256 visitor hashes with a configurable deduplication window
- **Domain Allowlist:** Restrict tracking to your own domains (`ALLOWED_DOMAINS=example.com,*.example.com`)
- **Interactive Dashboard & Badge Builder:** Built-in 30-day Chart.js analytics page with a collapsible live badge customizer, synced color pickers, preview-mode toggle, and one-click embed code generator

---

## Quick Start

### Production (`ghcr.io/mat-ocl/hits:latest`)

```bash
docker compose up -d
```

### Local Test Build

```bash
docker compose -f ./compose-testbuild.yaml up --build -d
```

Once running, visit `http://localhost:8000` for the service landing page or `http://localhost:8000/example.com` to open the analytics dashboard and badge builder for `example.com`.

---

## Endpoints

Replace `{page}` with `{domain.tld}` or `{domain.tld}/{subpath}` (e.g. `example.com/blog/post-1`):

| Endpoint | Description | Increments Counter? |
| :--- | :--- | :--- |
| `GET /{page}.svg` | Renders a customizable SVG hit counter badge | Yes (unless `?preview` or `?no_count`) |
| `GET /{page}.gif` | Returns a 1×1 transparent GIF tracking pixel | Yes (unless `?preview` or `?no_count`) |
| `GET /{page}.png` | Returns a 1×1 transparent PNG tracking pixel | Yes (unless `?preview` or `?no_count`) |
| `GET /{page}.json` | Returns JSON metrics (`total`, `today`, `last_7_days`, `last_30_days`, `daily`) | Yes (unless `?preview` or `?no_count`) |
| `GET /{page}` | Renders the HTML analytics dashboard & interactive Badge Builder | No |
| `GET /health` | Redis connectivity healthcheck (`200 OK` or `503 Service Unavailable`) | No |

`HEAD` is accepted on every endpoint (`/`, `/health`, `/robots.txt`, `/favicon.ico`, and all tracking paths) and never counts. Page paths and extensions (`.svg`, `.gif`, `.png`, `.json`) are case-insensitive (`Example.com/Blog` and `example.com/blog` share one counter), and only the single trailing endpoint extension is stripped. During a brief Redis outage, `.gif`/`.png` still return pixels and `.svg` falls back to a `hits | ?` badge so embedded images never break.

---

## Badge Customization (`/{page}.svg`)

Customize the SVG badge using query parameters:

| Parameter | Default | Description |
| :--- | :--- | :--- |
| `style` | `flat` | Badge style: `flat`, `flat-square`, `plastic`, `for-the-badge`, or `social` (light background; ignores `color`/`labelColor`) |
| `period` | `all` | Counter window (case-insensitive): `all`, `today`, `7d` (`weekly`), or `30d` (`monthly`) |
| `label` | *period name* | Custom left-side label text, up to 100 characters (defaults to `hits`, `today`, `7d`, or `30d`) |
| `color` | `4c1` | Right-side background color (hex code like `38bdf8` or named color like `brightgreen`, `blue`, `orange`) |
| `labelColor` | `555` | Left-side background color (hex code or named color) |
| `logo` | *none* | [Simple Icons](https://simpleicons.org/) slug (e.g. `github`, `python`, `docker`) |
| `logoColor` | `fff` | Icon fill color (hex code or named color; flipped to `#333` for light colors on `social` badges) |
| `link` | `false` | Wrap the internal SVG in an `<a href="/{page}">` link (`?link` or `?link=true`; `false`/`0`/`no` disables) |
| `preview` / `no_count` | *none* | Render the badge (or `.json` / `.gif` / `.png`) without incrementing the hit counter (`?preview` or `?no_count`; `false`/`0`/`no` disables) |

### Embed Examples

**Markdown:**
```markdown
[![Hits](https://hits.example.com/mysite.com/blog.svg?style=flat-square&color=38bdf8&logo=rss)](https://hits.example.com/mysite.com/blog)
```

**HTML Badge:**
```html
<a href="https://hits.example.com/mysite.com/blog">
  <img src="https://hits.example.com/mysite.com/blog.svg?period=7d&label=weekly+views" alt="Hits">
</a>
```

**Silent 1×1 Tracking Pixel:**
```html
<img src="https://hits.example.com/mysite.com/blog.gif" alt="" width="1" height="1" style="display:none">
```

---

## Upgrading

> **Breaking changes (after v0.1.9):**
> - **`TRUST_PROXY_HEADERS` now defaults to `false`.** If you run `hits` behind a reverse proxy (nginx, Traefik, Caddy, Cloudflare) and never set it, set `TRUST_PROXY_HEADERS=true` (and `TRUSTED_PROXY_HOPS` if there is more than one proxy). Otherwise every visitor looks like the proxy's IP and counts collapse to one visit per de-duplication window.
> - **Page keys are now lowercased.** Existing counters stored under mixed-case paths (like `Example.com/Blog`) remain in Redis under their old keys, while new requests count under `example.com/blog`.
> - **Per-IP creation limit (`NEW_PAGES_PER_MINUTE=60`).** Creating new pages and fetching uncached logos are capped at 60/min per IP by default (counting existing pages is unlimited). Set `NEW_PAGES_PER_MINUTE=0` to disable.
> - **JSON `daily` values are integers** instead of strings.

---

## Configuration (Environment Variables)

| Variable | Default | Description |
| :--- | :--- | :--- |
| `REDIS_URL` | `redis://localhost:6379` | Redis connection URL |
| `DEDUPE_WINDOW_SECONDS` | `600` | Seconds before a repeat visit from the same IP to the same page is counted again |
| `ALLOWED_DOMAINS` | `*` | Comma-separated allowlist of trackable domains (supports exact `example.com` and wildcard `*.example.com`) |
| `TRUST_PROXY_HEADERS` | `false` | Read the client IP from `X-Forwarded-For`. Only enable behind a reverse proxy that sets that header, with port 8000 not published directly; otherwise anyone can fake the header and inflate counts |
| `TRUSTED_PROXY_HOPS` | `1` | Number of proxies that append to `X-Forwarded-For` (e.g. `2` for Cloudflare in front of nginx/Traefik). The client IP is taken that many entries from the right |
| `NEW_PAGES_PER_MINUTE` | `60` | Max new pages (and new, uncached logos) one IP can create per minute (`0` disables). Stops one client filling Redis with junk keys or hammering the icon CDN; counting existing pages is not limited |
| `HASH_SALT` | *random 256-bit hex* | Secret salt mixed into daily-rotating visitor IP hashes. Set a fixed value so a restart does not forget recent visitors |
| `APP_VERSION` | `0.1.0-dev` | Application version string displayed in the dashboard footer |

---

## Development & Testing

Install dependencies and run the test suite:

```bash
pip install -r requirements.txt
python -m unittest discover -s tests -v
```
