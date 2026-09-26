# Crawl4AI reference (as used by `harvester`)

A practical map of [Crawl4AI](https://docs.crawl4ai.com/) 0.9.x — the pieces this
project actually orchestrates, with just enough API to be useful, and where each
one is wired in. Sources are linked per section.

## Mental model

Crawl4AI is a browser-driven crawler that turns pages into **LLM-ready
Markdown** and **structured data**. Everything flows through one object:

```python
from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig, CacheMode

async with AsyncWebCrawler(config=BrowserConfig(headless=True)) as crawler:
    result = await crawler.arun(url, config=CrawlerRunConfig(cache_mode=CacheMode.BYPASS))
```

- **`BrowserConfig`** — process-level: headless, downloads, proxy, stealth. One per crawler.
- **`CrawlerRunConfig`** — per-run: caching, screenshots, extraction strategy, deep-crawl strategy, streaming, image filters.
- **`CrawlResult`** — the output (see fields below).

`harvester` centralises all of this in [`crawl/engine.py`](../src/harvester/crawl/engine.py) so tasks never touch the crawler directly.

## CrawlResult — what you get back

Key fields (full list via `CrawlResult.model_fields`):

| field | contents |
|---|---|
| `markdown` | `str` or object with `.raw_markdown` — the LLM-ready text |
| `html`, `cleaned_html`, `fit_html` | raw / sanitised / content-focused HTML |
| `media` | `{"images": [...], "videos": [...], "audios": [...]}` |
| `links` | `{"internal": [...], "external": [...]}` |
| `extracted_content` | JSON string from an extraction strategy |
| `screenshot`, `pdf`, `mhtml` | captures (base64 / bytes) |
| `downloaded_files` | paths for click-triggered downloads |
| `metadata` | includes deep-crawl `score` and `depth` |
| `tables`, `network_requests`, `console_messages` | advanced capture |
| `success`, `error_message`, `status_code` | outcome |

**`result.media["images"]`** items carry: `src`, `alt`, `desc` (nearby text —
*often the whole page*, so cap it), `score` (0-10 prominence heuristic),
`width`, `height`, `type`. → used in [`crawl/media.py`](../src/harvester/crawl/media.py).
Sources: [link-media](https://docs.crawl4ai.com/core/link-media/).

## Markdown generation & content filters

`DefaultMarkdownGenerator` + a content filter produces `fit_markdown` (denoised):
`PruningContentFilter` (heuristic), `BM25ContentFilter` (query-driven),
`LLMContentFilter` (model-driven). Configure via
`CrawlerRunConfig(markdown_generator=...)`.
Source: [markdown-generation](https://docs.crawl4ai.com/core/markdown-generation/),
[content-selection](https://docs.crawl4ai.com/core/content-selection/).

## Extraction — LLM-free vs LLM

**Schema (CSS/XPath), no LLM — the fast path.** Define a container + fields:

```python
from crawl4ai import JsonCssExtractionStrategy
schema = {"name": "Products", "baseSelector": "div.product",
          "fields": [{"name": "title", "selector": "h2", "type": "text"},
                     {"name": "price", "selector": ".price", "type": "text"}]}
CrawlerRunConfig(extraction_strategy=JsonCssExtractionStrategy(schema))
```
Supports nested (`type: "nested"`) and repeated (`type: "nested_list"`) fields.

**Generate that schema once with an LLM, then reuse it forever:**

```python
schema = JsonCssExtractionStrategy.generate_schema(
    html=sample_html, schema_type="CSS",
    query="Extract each product's title and price",
    llm_config=LLMConfig(provider="openai/gpt-4o", api_token="..."))
# save schema -> every later extraction is pure CSS, zero LLM cost
```
This is the core idea behind `harvester`'s **site profiles**: learn a site's
structure once → deterministic, free extraction after.
→ [`crawl/profiles.py`](../src/harvester/crawl/profiles.py),
[`tasks/site_learn.py`](../src/harvester/tasks/site_learn.py).

**LLM extraction (schema-less).** `LLMExtractionStrategy(llm_config=..., instruction=...)`
extracts by natural-language instruction when structure is irregular.
→ [`tasks/extract.py`](../src/harvester/tasks/extract.py).
Sources: [no-llm-strategies](https://docs.crawl4ai.com/extraction/no-llm-strategies/),
[llm-strategies](https://docs.crawl4ai.com/extraction/llm-strategies/).

## Deep crawling — traverse by relevance

```python
from crawl4ai import (BestFirstCrawlingStrategy, KeywordRelevanceScorer,
                      FilterChain, ContentTypeFilter, DomainFilter)
strategy = BestFirstCrawlingStrategy(
    max_depth=2, max_pages=25,
    url_scorer=KeywordRelevanceScorer(keywords=["dolphin", "ocean"], weight=0.7),
    filter_chain=FilterChain([ContentTypeFilter(allowed_types=["text/html"]),
                              DomainFilter(allowed_domains=["example.com"])]))
CrawlerRunConfig(deep_crawl_strategy=strategy, stream=True)  # async-for results
```

- **Strategies**: `BFSDeepCrawlStrategy` (breadth), `DFSDeepCrawlStrategy` (depth), `BestFirstCrawlingStrategy` (score-ordered — spend budget where the query hits).
- **Filters**: `URLPatternFilter`, `DomainFilter`, `ContentTypeFilter`, `ContentRelevanceFilter`, `SEOFilter`.
- **Scorers**: `KeywordRelevanceScorer`, `FreshnessScorer`, `PathDepthScorer`, `DomainAuthorityScorer`, `CompositeScorer`.
- Result `metadata` carries `score` and `depth`.
→ [`crawl/engine.py`](../src/harvester/crawl/engine.py) `deep_crawl()`.
Source: [deep-crawling](https://docs.crawl4ai.com/core/deep-crawling/).

## Adaptive crawling — "gather until sufficient"

```python
from crawl4ai import AdaptiveCrawler, AdaptiveConfig
adaptive = AdaptiveCrawler(crawler, config=AdaptiveConfig(
    strategy="statistical",   # no LLM; "embedding" is semantic but needs a model
    max_pages=20, confidence_threshold=0.7, save_state=True, state_path="state.jsonl"))
state = await adaptive.digest(start_url=url, query="async context managers")
adaptive.print_stats(); pages = adaptive.get_relevant_content(top_k=5)
```
Scores coverage/consistency/saturation and stops when confident. `statistical`
needs no API calls — a zero-cost reachability + relevance probe. State persists
for resume. → `engine.adaptive()`, used in `site-learn`.
Source: [adaptive-crawling](https://docs.crawl4ai.com/core/adaptive-crawling/).

## URL seeding & domain mapping

`AsyncUrlSeeder` + `SeedingConfig` bulk-discover URLs (sitemaps, Common Crawl)
before crawling; `DomainMapper` builds site structure. Useful when you want a
candidate URL list without walking links. (Not yet wired into `harvester` — a
natural next discovery source for `media-harvest`.)
Source: [url-seeding](https://docs.crawl4ai.com/core/url-seeding/).

## Media & file downloading

- Images/videos/audios are auto-collected into `result.media` (no download).
- To download click-triggered files: `BrowserConfig(accept_downloads=True, downloads_path=...)` + `js_code` to click, then read `result.downloaded_files`.
- To grab known image URLs, just fetch the bytes yourself (that's what `harvester` does — protocol-relative `//host/…` srcs must be resolved with `urljoin(page_url, src)`).
- Filters: `CrawlerRunConfig(exclude_external_images=True, exclude_all_images=True)`.
Source: [file-downloading](https://docs.crawl4ai.com/advanced/file-downloading/).

## Multi-URL, dispatchers & rate limiting

`arun_many()` with a dispatcher parallelises crawls:
`MemoryAdaptiveDispatcher` (backs off on memory pressure), `SemaphoreDispatcher`
(fixed concurrency), plus `RateLimiter` and `CrawlerMonitor`. Reach for these
when `media-harvest` scales to many pages/sites.
Source: [multi-url-crawling](https://docs.crawl4ai.com/advanced/multi-url-crawling/).

## Sessions, hooks, identity, anti-bot

- **Sessions**: reuse one browser context across `arun` calls via `session_id` for multi-step flows (login → navigate → extract).
- **Hooks**: `on_page_context_created`, `before_goto`, `after_goto`, … for auth, cookies, custom JS.
- **Identity / anti-bot**: `UndetectedAdapter`, stealth, `GeolocationConfig`, `ProxyConfig` + `RoundRobinProxyStrategy`, `magic=True`.
- **Virtual scroll / lazy load**: `VirtualScrollConfig`, `scan_full_page`, `wait_for`.
Sources: [hooks-auth](https://docs.crawl4ai.com/advanced/hooks-auth/),
[identity-based-crawling](https://docs.crawl4ai.com/advanced/identity-based-crawling/),
[session-management](https://docs.crawl4ai.com/advanced/session-management/).

## LLM configuration (any provider via LiteLLM)

```python
from crawl4ai import LLMConfig
LLMConfig(provider="ollama/llama3.2", base_url="http://127.0.0.1:11434")  # local, no key
LLMConfig(provider="gemini/gemini-flash-latest", api_token="...")
LLMConfig(provider="openai/gpt-4o-mini", api_token="...")
```
`harvester` wraps this behind `LLMProvider.crawl4ai_config()` so its own Ollama
client and Crawl4AI's strategies share one credential source.
→ [`llm/`](../src/harvester/llm/).

## How `harvester` maps onto Crawl4AI

| harvester piece | Crawl4AI feature |
|---|---|
| `crawl` task | `arun` + `LLMExtractionStrategy` / screenshot vision |
| `extract` task | `JsonCssExtractionStrategy` (schema) / `LLMExtractionStrategy` (instruction) |
| `site-learn` task | `AdaptiveCrawler.digest` + `generate_schema` (once, cached) |
| `media-harvest` task | `BestFirstCrawlingStrategy` + `KeywordRelevanceScorer` + `result.media` |
| `SiteProfile` | a saved `generate_schema` result + search-URL template |
| `CrawlEngine` | `AsyncWebCrawler` + `BrowserConfig`/`CrawlerRunConfig` |
| matchers | post-processing of `result.media` scores (+ optional vision LLM) |

## Gotchas (learned building this)

- **`img["desc"]` is often the whole page** — identical for every image; cap it and rank on `alt`/`src`, not `desc`.
- **Protocol-relative srcs** (`//upload.wikimedia.org/…`) break `urllib`; resolve with `urljoin(page_url, src)`.
- **Deep crawl streams**: `arun` returns an async iterator when `stream=True` — `async for result in await crawler.arun(...)`.
- **`generate_schema` self-validates** (`max_refinements`) and can still return junk on odd markup — treat as best-effort.
- **Adaptive `statistical` needs no LLM**; `embedding` does (an embedding model + calls).
- Ollama has two routes with different model names (local daemon `*-cloud`, no key vs `https://ollama.com`, key required) — see the parent `self-hosted/CLAUDE.md`.
