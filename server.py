"""
server.py — Axion Search · High-Performance FastAPI Search Engine
Run: uvicorn server:app --host 0.0.0.0 --port 8000
"""

from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse
from fastapi.middleware.cors import CORSMiddleware
from opensearchpy import OpenSearch
from database import Database
import math
import os

# ── Connections ───────────────────────────────────────────────────────────────
DB_PATH = os.environ.get("INDEX_DB", "index.db")
db = Database(DB_PATH)

OPENSEARCH_HOST = os.environ.get("OPENSEARCH_HOST", "localhost")
OPENSEARCH_PORT = int(os.environ.get("OPENSEARCH_PORT", 9200))
INDEX_NAME = "web_pages"

es_client = OpenSearch(
    hosts=[{"host": OPENSEARCH_HOST, "port": OPENSEARCH_PORT}],
    use_ssl=False,
    verify_certs=False,
    ssl_show_warn=False
)

app = FastAPI(title="Axion Search", version="2.1")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET"],
    allow_headers=["*"],
)

# ── Helper Search Functions ───────────────────────────────────────────────────

def execute_opensearch_fast(q_string: str, limit: int, offset: int):
    """Lightning-fast search utilizing native Lucene highlights for snippets."""
    if not es_client.ping():
        return 0, []

    search_query = {
        "from": offset,
        "size": limit,
        "query": {
            "multi_match": {
                "query": q_string,
                "fields": ["title^2", "body"],
                "fuzziness": "AUTO"
            }
        },
        "highlight": {
            "fields": {
                "body": {
                    "fragment_size": 180,
                    "number_of_fragments": 1,
                    "pre_tags": ["<mark>"],
                    "post_tags": ["</mark>"]
                }
            }
        }
    }

    try:
        response = es_client.search(body=search_query, index=INDEX_NAME)
        total_hits = response["hits"]["total"]["value"]

        parsed_results = []
        for hit in response["hits"]["hits"]:
            source = hit["_source"]
            highlight = hit.get("highlight", {})

            if highlight and "body" in highlight:
                snippet = highlight["body"][0]
            else:
                body_text = source.get("body") or ""
                snippet = body_text[:180] + "…" if len(body_text) > 180 else body_text

            parsed_results.append({
                "url": source.get("url"),
                "title": source.get("title") or source.get("url"),
                "snippet": snippet
            })

        return total_hits, parsed_results
    except Exception as e:
        print(f"Query Error: {e}")
        return 0, []

def get_opensearch_only_count():
    """Reads only the total page count from OpenSearch metadata (< 1ms)."""
    try:
        if es_client.indices.exists(index=INDEX_NAME):
            res = es_client.cat.indices(index=INDEX_NAME, format="json")
            return int(res[0]["docs.count"]) if res else 0
    except Exception:
        pass
    return 0

# ── HTML UI ───────────────────────────────────────────────────────────────────
HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Axion Search{query_title}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Syne:wght@400;500;700;800&family=DM+Mono:wght@300;400;500&family=DM+Sans:ital,wght@0,300;0,400;0,500;1,300&display=swap" rel="stylesheet">
<style>
  :root {{
    --bg:        #06080f;
    --surface:   #0c0f1a;
    --surface2:  #111520;
    --border:    rgba(255,255,255,0.07);
    --border-hi: rgba(99,179,255,0.35);
    --ax-blue:   #63b3ff;
    --ax-violet: #a78bfa;
    --ax-cyan:   #34d8c8;
    --ax-glow:   rgba(99,179,255,0.15);
    --text:      #e2e8f4;
    --muted:     #5a6480;
    --danger:    #ff6b6b;
    --radius:    10px;
  }}

  *, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}

  body {{
    font-family: 'DM Sans', sans-serif;
    background: var(--bg);
    color: var(--text);
    min-height: 100vh;
    overflow-x: hidden;
  }}

  /* ── Noise + radial background ── */
  body::before {{
    content: '';
    position: fixed;
    inset: 0;
    background:
      radial-gradient(ellipse 80% 60% at 20% -10%, rgba(99,179,255,0.08) 0%, transparent 60%),
      radial-gradient(ellipse 60% 50% at 80% 110%, rgba(167,139,250,0.07) 0%, transparent 55%);
    pointer-events: none;
    z-index: 0;
  }}

  /* ── TOPBAR ── */
  .topbar {{
    position: sticky;
    top: 0;
    z-index: 100;
    height: 64px;
    display: flex;
    align-items: center;
    gap: 1.5rem;
    padding: 0 2rem;
    background: rgba(6,8,15,0.85);
    backdrop-filter: blur(20px) saturate(180%);
    border-bottom: 1px solid var(--border);
  }}

  .logo {{
    font-family: 'Syne', sans-serif;
    font-weight: 800;
    font-size: 1.25rem;
    letter-spacing: -0.5px;
    color: var(--ax-blue);
    text-decoration: none;
    display: flex;
    align-items: center;
    gap: 0.5rem;
    white-space: nowrap;
    flex-shrink: 0;
  }}
  .logo-icon {{
    width: 28px; height: 28px;
    background: linear-gradient(135deg, var(--ax-blue), var(--ax-violet));
    border-radius: 7px;
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 0.8rem;
    color: #fff;
    font-weight: 700;
    box-shadow: 0 0 14px rgba(99,179,255,0.35);
  }}
  .logo em {{ color: var(--ax-violet); font-style: normal; }}

  /* ── SEARCH INPUT ── */
  .search-wrap {{
    flex: 1;
    max-width: 680px;
    position: relative;
  }}
  .search-wrap form {{
    display: flex;
    gap: 0;
    position: relative;
  }}
  .search-icon {{
    position: absolute;
    left: 14px;
    top: 50%;
    transform: translateY(-50%);
    color: var(--muted);
    pointer-events: none;
    z-index: 1;
    display: flex;
    align-items: center;
  }}
  .search-wrap input[type=search] {{
    flex: 1;
    background: var(--surface2);
    border: 1px solid var(--border);
    border-right: none;
    color: var(--text);
    padding: 0.6rem 1rem 0.6rem 2.75rem;
    font-size: 0.95rem;
    font-family: 'DM Sans', sans-serif;
    font-weight: 300;
    outline: none;
    border-radius: var(--radius) 0 0 var(--radius);
    transition: border-color 0.2s, box-shadow 0.2s;
    -webkit-appearance: none;
  }}
  .search-wrap input:focus {{
    border-color: var(--ax-blue);
    box-shadow: 0 0 0 3px var(--ax-glow), inset 0 0 0 1px rgba(99,179,255,0.1);
  }}
  .search-wrap input::placeholder {{ color: var(--muted); }}
  .search-wrap input::-webkit-search-cancel-button {{ display: none; }}
  .search-wrap button {{
    background: linear-gradient(135deg, var(--ax-blue), var(--ax-violet));
    color: #fff;
    border: none;
    padding: 0 1.4rem;
    font-weight: 500;
    font-size: 0.88rem;
    cursor: pointer;
    border-radius: 0 var(--radius) var(--radius) 0;
    font-family: 'Syne', sans-serif;
    letter-spacing: 0.3px;
    transition: opacity 0.15s, box-shadow 0.15s;
  }}
  .search-wrap button:hover {{
    opacity: 0.9;
    box-shadow: 0 0 18px rgba(99,179,255,0.3);
  }}

  /* ── HERO ── */
  .hero {{
    position: relative;
    z-index: 1;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    min-height: calc(100vh - 64px);
    padding: 2rem;
    gap: 2.5rem;
    text-align: center;
  }}

  .hero-wordmark {{
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 0.75rem;
    animation: fadeUp 0.7s ease both;
  }}
  .hero-icon {{
    width: 64px; height: 64px;
    background: linear-gradient(135deg, var(--ax-blue), var(--ax-violet));
    border-radius: 18px;
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 1.6rem;
    box-shadow: 0 0 40px rgba(99,179,255,0.3), 0 0 80px rgba(167,139,250,0.15);
    animation: pulse-glow 3s ease-in-out infinite;
  }}
  @keyframes pulse-glow {{
    0%, 100% {{ box-shadow: 0 0 40px rgba(99,179,255,0.3), 0 0 80px rgba(167,139,250,0.15); }}
    50% {{ box-shadow: 0 0 60px rgba(99,179,255,0.5), 0 0 120px rgba(167,139,250,0.25); }}
  }}
  .hero-title {{
    font-family: 'Syne', sans-serif;
    font-size: clamp(2.8rem, 8vw, 5.5rem);
    font-weight: 800;
    letter-spacing: -2px;
    line-height: 1;
    background: linear-gradient(135deg, var(--ax-blue) 0%, var(--ax-violet) 55%, var(--ax-cyan) 100%);
    -webkit-background-clip: text;
    -webkit-text-fill-color: transparent;
    background-clip: text;
  }}
  .hero-sub {{
    color: var(--muted);
    font-size: 1rem;
    font-weight: 300;
    letter-spacing: 0.3px;
    animation: fadeUp 0.7s 0.15s ease both;
  }}

  .hero .search-wrap {{
    max-width: 580px;
    width: 100%;
    animation: fadeUp 0.7s 0.25s ease both;
  }}
  .hero .search-wrap input {{ padding: 0.85rem 1.2rem 0.85rem 3rem; font-size: 1rem; }}
  .hero .search-wrap button {{ padding: 0 2rem; font-size: 0.95rem; }}

  .hero-tags {{
    display: flex;
    gap: 0.5rem;
    flex-wrap: wrap;
    justify-content: center;
    animation: fadeUp 0.7s 0.35s ease both;
  }}
  .hero-tag {{
    background: var(--surface2);
    border: 1px solid var(--border);
    color: var(--muted);
    padding: 0.3rem 0.85rem;
    border-radius: 999px;
    font-size: 0.8rem;
    font-family: 'DM Mono', monospace;
    cursor: pointer;
    transition: all 0.2s;
    text-decoration: none;
  }}
  .hero-tag:hover {{
    border-color: var(--ax-blue);
    color: var(--ax-blue);
    background: var(--ax-glow);
  }}

  @keyframes fadeUp {{
    from {{ opacity: 0; transform: translateY(18px); }}
    to   {{ opacity: 1; transform: translateY(0); }}
  }}

  /* ── RESULTS PAGE ── */
  .main {{
    position: relative;
    z-index: 1;
    max-width: 860px;
    margin: 0 auto;
    padding: 2rem 2rem 5rem;
  }}

  /* Stats bar */
  .stats-bar {{
    display: flex;
    gap: 0;
    margin-bottom: 1.75rem;
    border: 1px solid var(--border);
    border-radius: var(--radius);
    overflow: hidden;
    background: var(--surface);
  }}
  .stat-item {{
    flex: 1;
    padding: 0.75rem 1.25rem;
    border-right: 1px solid var(--border);
    display: flex;
    flex-direction: column;
    gap: 0.15rem;
  }}
  .stat-item:last-child {{ border-right: none; }}
  .stat-val {{
    font-family: 'Syne', sans-serif;
    font-size: 1.15rem;
    font-weight: 700;
    color: var(--ax-blue);
  }}
  .stat-label {{
    font-size: 0.72rem;
    color: var(--muted);
    font-family: 'DM Mono', monospace;
    text-transform: uppercase;
    letter-spacing: 0.5px;
  }}

  /* Meta line */
  .meta {{
    font-size: 0.82rem;
    color: var(--muted);
    margin-bottom: 1.4rem;
    font-family: 'DM Mono', monospace;
    display: flex;
    align-items: center;
    gap: 0.4rem;
  }}
  .meta strong {{ color: var(--ax-cyan); font-weight: 500; }}
  .meta-sep {{ color: var(--border); }}

  /* Result cards */
  .results-list {{ display: flex; flex-direction: column; gap: 0.75rem; }}

  .result {{
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    padding: 1.1rem 1.4rem 1.2rem;
    transition: border-color 0.2s, transform 0.15s, box-shadow 0.2s;
    animation: fadeUp 0.4s ease both;
  }}
  .result:hover {{
    border-color: var(--border-hi);
    transform: translateY(-1px);
    box-shadow: 0 4px 24px rgba(99,179,255,0.07);
  }}

  .result-domain {{
    font-family: 'DM Mono', monospace;
    font-size: 0.72rem;
    color: var(--ax-cyan);
    margin-bottom: 0.25rem;
    display: flex;
    align-items: center;
    gap: 0.4rem;
    opacity: 0.85;
  }}
  .result-domain-dot {{
    width: 5px; height: 5px;
    background: var(--ax-cyan);
    border-radius: 50%;
    opacity: 0.5;
    flex-shrink: 0;
  }}

  .result-title a {{
    font-family: 'Syne', sans-serif;
    font-size: 1rem;
    font-weight: 700;
    color: var(--text);
    text-decoration: none;
    line-height: 1.3;
    display: block;
    transition: color 0.15s;
  }}
  .result-title a:hover {{ color: var(--ax-blue); }}

  .result-url {{
    font-family: 'DM Mono', monospace;
    font-size: 0.7rem;
    color: var(--muted);
    margin-top: 0.2rem;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    opacity: 0.7;
  }}

  .result-snippet {{
    margin-top: 0.6rem;
    font-size: 0.875rem;
    color: #8a94ac;
    line-height: 1.65;
    font-weight: 300;
  }}
  .result-snippet mark {{
    background: transparent;
    color: var(--ax-blue);
    font-weight: 500;
  }}

  /* No results */
  .no-results {{
    text-align: center;
    padding: 5rem 0;
    color: var(--muted);
  }}
  .no-results-icon {{
    font-size: 3rem;
    margin-bottom: 1rem;
    opacity: 0.3;
  }}
  .no-results p {{
    font-family: 'Syne', sans-serif;
    font-size: 1.1rem;
    font-weight: 700;
    color: var(--muted);
    margin-bottom: 0.5rem;
  }}
  .no-results small {{
    font-size: 0.82rem;
    color: var(--muted);
    opacity: 0.6;
  }}

  /* Pagination */
  .pagination {{
    display: flex;
    gap: 0.4rem;
    align-items: center;
    margin-top: 2.5rem;
    flex-wrap: wrap;
  }}
  .page-btn {{
    background: var(--surface);
    border: 1px solid var(--border);
    color: var(--muted);
    padding: 0.45rem 0.9rem;
    border-radius: 7px;
    cursor: pointer;
    font-family: 'DM Mono', monospace;
    font-size: 0.82rem;
    text-decoration: none;
    transition: all 0.15s;
  }}
  .page-btn:hover {{
    border-color: var(--ax-blue);
    color: var(--ax-blue);
    background: var(--ax-glow);
  }}
  .page-btn.active {{
    background: linear-gradient(135deg, var(--ax-blue), var(--ax-violet));
    color: #fff;
    border-color: transparent;
    box-shadow: 0 0 14px rgba(99,179,255,0.3);
  }}
  .page-ellipsis {{
    color: var(--muted);
    font-family: 'DM Mono', monospace;
    font-size: 0.82rem;
    padding: 0 0.3rem;
  }}

  /* Scrollbar */
  ::-webkit-scrollbar {{ width: 6px; }}
  ::-webkit-scrollbar-track {{ background: var(--bg); }}
  ::-webkit-scrollbar-thumb {{ background: var(--surface2); border-radius: 99px; }}
  ::-webkit-scrollbar-thumb:hover {{ background: var(--muted); }}

  /* Responsive */
  @media (max-width: 600px) {{
    .topbar {{ padding: 0 1rem; gap: 0.75rem; }}
    .logo em {{ display: none; }}
    .main {{ padding: 1.25rem 1rem 4rem; }}
    .stats-bar {{ flex-wrap: wrap; }}
    .stat-item {{ min-width: 45%; border-right: none; border-bottom: 1px solid var(--border); }}
  }}
</style>
</head>
<body>
{body}
</body>
</html>"""


def _extract_domain(url: str) -> str:
    """Pull bare domain from a URL string."""
    if not url:
        return ""
    url = url.replace("https://", "").replace("http://", "").replace("www.", "")
    return url.split("/")[0]


def render_home():
    body = """
<div class="hero">
  <div class="hero-wordmark">
    <div class="hero-icon">⚡</div>
    <div class="hero-title">Axion Search</div>
    <p class="hero-sub">Self-hosted · Lightning fast · Fully yours</p>
  </div>

  <div class="search-wrap">
    <form action="/search" method="get" autocomplete="off">
      <svg class="search-icon" width="16" height="16" viewBox="0 0 24 24" fill="none"
           stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
        <circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/>
      </svg>
      <input type="search" name="q" placeholder="Search anything…" autofocus>
      <button type="submit">Search</button>
    </form>
  </div>

  <div class="hero-tags">
    <a class="hero-tag" href="/search?q=technology">technology</a>
    <a class="hero-tag" href="/search?q=science">science</a>
    <a class="hero-tag" href="/search?q=programming">programming</a>
    <a class="hero-tag" href="/search?q=news">news</a>
    <a class="hero-tag" href="/search?q=research">research</a>
  </div>
</div>"""
    return HTML_TEMPLATE.format(body=body, query_title="")


def render_results(query, total, results, page, per_page, stats_data):
    pages = max(1, math.ceil(total / per_page))

    # Stats bar
    frontier_items = ""
    if stats_data['frontier_total'] > 0:
        frontier_items = f"""
        <div class="stat-item">
          <div class="stat-val">{stats_data['frontier_total']:,}</div>
          <div class="stat-label">discovered</div>
        </div>
        <div class="stat-item">
          <div class="stat-val">{stats_data['frontier_pending']:,}</div>
          <div class="stat-label">pending</div>
        </div>"""

    stats_html = f"""
<div class="stats-bar">
  <div class="stat-item">
    <div class="stat-val">{stats_data['indexed_pages']:,}</div>
    <div class="stat-label">pages indexed</div>
  </div>
  {frontier_items}
</div>"""

    meta = f"""
<div class="meta">
  <strong>{total:,} results</strong>
  <span class="meta-sep">·</span>
  for <strong>"{query}"</strong>
</div>"""

    if not results:
        cards = """
<div class="no-results">
  <div class="no-results-icon">∅</div>
  <p>No results found</p>
  <small>Try different keywords or check your spelling</small>
</div>"""
    else:
        cards = '<div class="results-list">'
        for i, r in enumerate(results):
            title   = r["title"] or r["url"]
            snippet = r["snippet"] or ""
            url     = r["url"] or ""
            domain  = _extract_domain(url)
            delay   = i * 0.04
            cards  += f"""
<div class="result" style="animation-delay:{delay:.2f}s">
  <div class="result-domain">
    <span class="result-domain-dot"></span>
    {domain}
  </div>
  <div class="result-title"><a href="{url}" target="_blank" rel="noopener noreferrer">{title}</a></div>
  <div class="result-url">{url}</div>
  <div class="result-snippet">{snippet}</div>
</div>"""
        cards += "</div>"

    # Pagination — show up to 10 pages + ellipsis
    pager = '<div class="pagination">'
    if page > 1:
        pager += f'<a class="page-btn" href="/search?q={query}&page={page - 1}">← prev</a>'
    for p in range(1, min(pages + 1, 11)):
        active = "active" if p == page else ""
        pager += f'<a class="page-btn {active}" href="/search?q={query}&page={p}">{p}</a>'
    if pages > 10:
        pager += f'<span class="page-ellipsis">… {pages}</span>'
    if page < pages:
        pager += f'<a class="page-btn" href="/search?q={query}&page={page + 1}">next →</a>'
    pager += "</div>"

    body = f"""
<div class="topbar">
  <a class="logo" href="/">
    <div class="logo-icon">⚡</div>
    Axion<em>Search</em>
  </a>
  <div class="search-wrap">
    <form action="/search" method="get" autocomplete="off">
      <svg class="search-icon" width="16" height="16" viewBox="0 0 24 24" fill="none"
           stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
        <circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/>
      </svg>
      <input type="search" name="q" value="{query}" autofocus>
      <button type="submit">Search</button>
    </form>
  </div>
</div>
<div class="main">
  {stats_html}
  {meta}
  {cards}
  {pager}
</div>"""
    return HTML_TEMPLATE.format(body=body, query_title=f" — {query}")


# ── Routes ────────────────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def home():
    return render_home()


@app.get("/search", response_class=HTMLResponse)
async def search_ui(q: str = "", page: int = 1):
    if not q.strip():
        return render_home()
    per_page = 20
    offset   = (page - 1) * per_page

    total, results = execute_opensearch_fast(q.strip(), limit=per_page, offset=offset)
    os_count = get_opensearch_only_count()

    fast_stats = {
        "indexed_pages": os_count,
        "frontier_total": 0,
        "frontier_pending": 0
    }

    return render_results(q, total, results, page, per_page, fast_stats)


@app.get("/api/search")
async def search_api(
    q: str = Query(..., description="Search query"),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
):
    offset = (page - 1) * per_page
    total, results = execute_opensearch_fast(q.strip(), limit=per_page, offset=offset)
    return {
        "query":   q,
        "total":   total,
        "page":    page,
        "results": results,
    }


@app.get("/api/stats")
async def stats_api():
    """Route to hit explicitly when you want deep metrics from the SQLite index."""
    try:
        sqlite_stats = db.stats()
    except Exception:
        sqlite_stats = {}
    return {
        "indexed_pages": get_opensearch_only_count(),
        **sqlite_stats
    }