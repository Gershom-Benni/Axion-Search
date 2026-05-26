"""
crawler.py — Async web crawler with SQLite + FTS5 indexing
"""

import asyncio
import aiohttp
import logging
import time
import json
import re
from urllib.parse import urljoin, urlparse, urldefrag
from urllib.robotparser import RobotFileParser
from collections import defaultdict
from bs4 import BeautifulSoup
from database import Database

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler("crawler.log"),
        logging.StreamHandler()
    ]
)
log = logging.getLogger(__name__)

# ── Configuration ────────────────────────────────────────────────────────────
MAX_WORKERS        = 20          # concurrent async workers
MAX_PAGES          = 500_000     # stop after this many pages (0 = unlimited)
MAX_DEPTH          = 6           # max link depth from seed
CRAWL_DELAY        = 1.0         # seconds between requests to the SAME domain
REQUEST_TIMEOUT    = 15          # seconds per request
MAX_CONTENT_BYTES  = 2 * 1024 * 1024  # skip pages > 2 MB
USER_AGENT         = "MySearchBot/1.0 (+https://yourdomain/bot)"
ALLOWED_SCHEMES    = {"http", "https"}
SKIP_EXTENSIONS    = {
    ".jpg", ".jpeg", ".png", ".gif", ".svg", ".webp", ".ico",
    ".mp4", ".mp3", ".avi", ".mov", ".pdf", ".zip", ".tar",
    ".gz", ".exe", ".dmg", ".apk", ".css", ".js", ".woff",
    ".woff2", ".ttf", ".eot", ".xml", ".json",
}

# ── Robots.txt cache ─────────────────────────────────────────────────────────
_robots_cache: dict[str, RobotFileParser] = {}
_robots_lock = asyncio.Lock()

async def fetch_robots(session: aiohttp.ClientSession, base_url: str) -> RobotFileParser:
    async with _robots_lock:
        if base_url in _robots_cache:
            return _robots_cache[base_url]
        rp = RobotFileParser()
        robots_url = base_url.rstrip("/") + "/robots.txt"
        try:
            async with session.get(robots_url, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                if resp.status == 200:
                    text = await resp.text(errors="replace")
                    rp.parse(text.splitlines())
        except Exception:
            pass  # no robots.txt = everything allowed
        _robots_cache[base_url] = rp
        return rp

def allowed_by_robots(rp: RobotFileParser, url: str) -> bool:
    try:
        return rp.can_fetch(USER_AGENT, url)
    except Exception:
        return True

# ── URL utilities ─────────────────────────────────────────────────────────────
def normalize_url(url: str) -> str | None:
    try:
        url, _ = urldefrag(url)          # strip fragments
        p = urlparse(url)
        if p.scheme not in ALLOWED_SCHEMES:
            return None
        ext = p.path.rsplit(".", 1)[-1].lower()
        if f".{ext}" in SKIP_EXTENSIONS:
            return None
        # Normalize trailing slash on bare domains
        path = p.path or "/"
        return p._replace(path=path, query=p.query, fragment="").geturl()
    except Exception:
        return None

def extract_links(base_url: str, html: str) -> list[str]:
    soup = BeautifulSoup(html, "lxml")
    links = []
    for tag in soup.find_all("a", href=True):
        href = tag["href"].strip()
        if not href or href.startswith(("javascript:", "mailto:", "tel:")):
            continue
        full = urljoin(base_url, href)
        norm = normalize_url(full)
        if norm:
            links.append(norm)
    return links

def extract_text(html: str) -> tuple[str, str]:
    """Returns (title, body_text)"""
    soup = BeautifulSoup(html, "lxml")
    # Remove noise
    for tag in soup(["script", "style", "nav", "footer", "header", "aside"]):
        tag.decompose()
    title = (soup.title.string or "").strip() if soup.title else ""
    body  = re.sub(r"\s+", " ", soup.get_text(separator=" ")).strip()
    return title, body[:50_000]   # cap at 50k chars per page

# ── Per-domain rate limiter ───────────────────────────────────────────────────
_domain_last_access: dict[str, float] = defaultdict(float)
_domain_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

async def domain_wait(domain: str):
    async with _domain_locks[domain]:
        now = time.monotonic()
        wait = CRAWL_DELAY - (now - _domain_last_access[domain])
        if wait > 0:
            await asyncio.sleep(wait)
        _domain_last_access[domain] = time.monotonic()

# ── Frontier (BFS queue with persistence) ────────────────────────────────────
class Frontier:
    def __init__(self, db: Database):
        self.db  = db
        self.queue: asyncio.Queue = asyncio.Queue()
        self._seen: set[str] = set()

    async def load(self):
        """Reload pending URLs from DB on resume."""
        pending = self.db.get_pending_urls()
        for url, depth in pending:
            if url not in self._seen:
                self._seen.add(url)
                await self.queue.put((url, depth))
        log.info(f"Frontier loaded {len(self._seen)} URLs from DB.")

    async def add(self, url: str, depth: int):
        if url in self._seen:
            return
        self._seen.add(url)
        self.db.enqueue_url(url, depth)
        await self.queue.put((url, depth))

    async def get(self) -> tuple[str, int]:
        return await self.queue.get()

    def task_done(self):
        self.queue.task_done()

    def empty(self) -> bool:
        return self.queue.empty()

    def size(self) -> int:
        return self.queue.qsize()

# ── Worker ────────────────────────────────────────────────────────────────────
async def worker(
    worker_id: int,
    frontier: Frontier,
    db: Database,
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    stats: dict,
):
    while True:
        url, depth = await frontier.get()
        try:
            if MAX_PAGES > 0 and stats["crawled"] >= MAX_PAGES:
                frontier.task_done()
                continue

            parsed = urlparse(url)
            base   = f"{parsed.scheme}://{parsed.netloc}"
            domain = parsed.netloc

            # robots.txt check
            rp = await fetch_robots(session, base)
            if not allowed_by_robots(rp, url):
                db.mark_crawled(url, status="blocked")
                stats["skipped"] += 1
                frontier.task_done()
                continue

            await domain_wait(domain)

            async with semaphore:
                try:
                    async with session.get(
                        url,
                        timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT),
                        max_redirects=5,
                        allow_redirects=True,
                    ) as resp:
                        content_type = resp.headers.get("Content-Type", "")
                        if "text/html" not in content_type:
                            db.mark_crawled(url, status="non-html")
                            frontier.task_done()
                            stats["skipped"] += 1
                            continue

                        # Size guard
                        size = int(resp.headers.get("Content-Length", 0))
                        if size > MAX_CONTENT_BYTES:
                            db.mark_crawled(url, status="too-large")
                            frontier.task_done()
                            stats["skipped"] += 1
                            continue

                        html = await resp.text(errors="replace")
                        if len(html) > MAX_CONTENT_BYTES:
                            db.mark_crawled(url, status="too-large")
                            frontier.task_done()
                            stats["skipped"] += 1
                            continue

                        final_url = str(resp.url)
                        title, body = extract_text(html)
                        db.index_page(final_url, title, body, depth, int(resp.status))
                        db.mark_crawled(url, status="ok")
                        stats["crawled"] += 1

                        if stats["crawled"] % 500 == 0:
                            log.info(
                                f"[worker-{worker_id}] crawled={stats['crawled']} "
                                f"queue={frontier.size()} skipped={stats['skipped']}"
                            )

                        # Discover links
                        if depth < MAX_DEPTH:
                            for link in extract_links(final_url, html):
                                if not db.is_seen(link):
                                    await frontier.add(link, depth + 1)

                except aiohttp.ClientError as e:
                    db.mark_crawled(url, status=f"error:{type(e).__name__}")
                    stats["errors"] += 1
                except asyncio.TimeoutError:
                    db.mark_crawled(url, status="timeout")
                    stats["errors"] += 1

        except Exception as e:
            log.exception(f"[worker-{worker_id}] Unexpected error on {url}: {e}")
        finally:
            frontier.task_done()

# ── Main entry ────────────────────────────────────────────────────────────────
async def run_crawler(seeds: list[str], db_path: str = "index.db"):
    db       = Database(db_path)
    frontier = Frontier(db)
    stats    = {"crawled": 0, "skipped": 0, "errors": 0}

    # Load seeds or resume
    await frontier.load()
    if frontier.empty():
        for seed in seeds:
            norm = normalize_url(seed)
            if norm:
                await frontier.add(norm, depth=0)
        log.info(f"Starting fresh crawl with {len(seeds)} seed(s).")
    else:
        log.info("Resuming crawl from existing frontier.")

    semaphore = asyncio.Semaphore(MAX_WORKERS)
    connector = aiohttp.TCPConnector(limit=MAX_WORKERS + 10, ssl=False)
    headers   = {"User-Agent": USER_AGENT}

    async with aiohttp.ClientSession(connector=connector, headers=headers) as session:
        tasks = [
            asyncio.create_task(
                worker(i, frontier, db, session, semaphore, stats)
            )
            for i in range(MAX_WORKERS)
        ]
        await frontier.queue.join()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    log.info(f"Crawl complete. {stats}")
    db.close()


if __name__ == "__main__":
    import sys
    seeds = sys.argv[1:] or ["https://example.com"]
    asyncio.run(run_crawler(seeds))