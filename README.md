# scrapper

A modular, multi-task web-harvesting framework built on
[Crawl4AI](https://docs.crawl4ai.com/).
Point it at a URL, pick a task, and it writes a self-contained **task folder**
with everything it did: responses, params, extractions, and downloads.

Designed to be consumed by other applications: as a local **service** (REST API +
MCP for agents like Hermes, Claude, or n8n), or via the CLI with JSON output.

Licensed under the [MIT License](LICENSE).
This license covers the project code, not content fetched from third-party websites or dependencies.

## Setup

Requires Python 3.11+ and [Poetry](https://python-poetry.org/).

```bash
cd /path/to/scrapper
poetry install
poetry run crawl4ai-setup      # installs the Playwright browser
poetry run harvest doctor      # check env, providers, browser
```

Copy `.env.example` to `.env` and fill in your keys.
**No LLM is required**: the default `--provider none` path crawls and matches by
keyword with zero API keys.

## CLI Usage

The primary interface is the `harvest` command:

```bash
poetry run harvest <subcommand> [options]
```

Or use the wrapper script for external consumption:

```bash
./bin/scrapper <subcommand> [options]
```

### Machine-readable output (for other tools)

Pass `--json` before the subcommand to get structured JSON on stdout:

```bash
./bin/scrapper --json crawl https://example.com
./bin/scrapper --json media-harvest https://example.com --query "cats" --limit 5
```

## Tasks

Every subcommand builds a spec, creates `runs/<id>/`, and runs the task.

```bash
# 1. Crawl one page to Markdown (+ optional LLM summary or vision)
harvest crawl https://example.com
harvest crawl https://docs.crawl4ai.com/core/quickstart/ --provider ollama
harvest crawl https://example.com --provider ollama --model gemma4 --vision

# 2. Structured extraction: CSS schema (no LLM) or an LLM instruction
harvest extract https://news.ycombinator.com --schema schema.json
harvest extract https://example.com --provider gemini \
  --instruction "Extract the page title and a one-line summary"

# 3. Learn a site once, cache to profiles/<domain>.json
harvest site-learn https://commons.wikimedia.org --query "dolphin"

# 3b. Fetch news headlines for a topic (zero-key Google News)
harvest news --query "Nvidia earnings" --country US --since-days 7 --limit 20

# 4. FLAGSHIP: find and download media matching a query
harvest media-harvest https://en.wikipedia.org/wiki/Dolphin \
  --query "bottlenose dolphin" --limit 8 --match keyword
harvest media-harvest https://somesite.com \
  --query "black girl wearing hat" --match hybrid --provider gemini --limit 20

# Site adapters make each site turnkey:
harvest sites                       # list selectable adapters
harvest media-harvest "https://www.pexels.com/" --query ai \
  --match order --limit 5 --max-pages 1 --max-depth 0
harvest media-harvest "https://ncs.io/music" --query electronic \
  --match order --limit 3 --max-pages 1 --max-depth 0

# Re-run any saved / hand-edited spec
harvest run runs/<id>/task.json
```

## The task folder

```text
runs/<task-id>/
  task.json        the resolved, hand-editable, re-runnable spec
  run.log          verbatim log of every crawl, LLM call, and download
  manifest.json    index: status, result, params, every page, extraction, and media item with provenance
  pages/           <n>.md / .png / .result.json per crawled page
  extractions/     structured JSON per page
  media/           downloaded files + <n>.meta.json sidecars (src, page, scores, dims)
  state/           adaptive crawl state (resume) + cached profile snapshot
```

## Consuming from another application

### As a service (REST + MCP)

```bash
poetry run harvest serve      # REST at http://127.0.0.1:8420/v1, docs at /docs, MCP at /mcp
bin/scrapper mcp              # MCP over stdio, for agents that spawn the server
docker compose up -d --build  # same service in Docker (needs HARVEST_API_KEY in .env)
```

Jobs run in the background (`POST /v1/jobs/<task>`, then poll or pass a
`callback_url`). Agents get one MCP tool per task plus job and result tools; every
result says where its files are (local path, HTTP url, `harvester://` resource) and
suggests the next tool calls. Gated sites use
the session from `harvest login <site>` or credentials uploaded with
`PUT /v1/sites/<site>/auth`. Full guide with Hermes, Claude Code, and n8n setups:
[docs/service.md](docs/service.md). In Hermes, run it on demand with the `/harvester` command: [docs/hermes.md](docs/hermes.md).

### From the CLI

Every run is fully specified by a JSON `TaskSpec`, so automation needs no bespoke
API. An **Execute Command** node can call:

```bash
# Human-readable output
./bin/scrapper media-harvest <url> --query "..." --site ...

# Machine-readable JSON output (parse with jq, Python, etc.)
./bin/scrapper --json media-harvest <url> --query "..." --limit 5
```

Then read `runs/<id>/manifest.json` for the structured result and
`runs/<id>/media/` for the files.
The `--json` flag emits the task folder path and summary so the caller knows
where to find everything.

## Extending (one class + one registry entry)

| To add... | Do this |
|---|---|
| a new **task** | class with `run(ctx)` in `src/harvester/tasks/`, `@TASKS.register("name")`, plus its input model in `inputs.py` with `@INPUTS.register("name")` (becomes a CLI subcommand, REST route, and MCP tool) |
| a new **media type** | `MediaKind` in `crawl/media.py`, `@MEDIA_KINDS.register(...)` |
| a **site with quirks** | `SiteAdapter` in `sites/`, `@SITES.register("name")`; read API keys/tokens with `self.secret(settings, "API_KEY")` |
| a **simple site module** | write `profiles/<domain>.json`: no code |
| a new **matcher** (e.g. CLIP) | class with async `score()` in `crawl/scoring.py`, `@MATCHERS.register(...)` |
| a new **LLM provider** | class in `llm/`, `@PROVIDERS.register("name")` |

## Layout

```text
src/harvester/
  cli.py __main__.py doctor.py     CLI, entrypoint, pre-flight check
  inputs.py                        typed task inputs: one source for CLI flags, REST bodies, MCP tools
  registry.py config.py models.py  the extension seam, settings/layering, data contracts
  service/                         runner (shared), job manager, REST API, MCP server
  logging.py context.py            run.log; the task-folder-as-object
  llm/                             providers: ollama, litellm/gemini, none
  crawl/                           engine (AsyncWebCrawler), profiles, media, scoring
  sites/                           site adapters: base, registry, generic, ncs, pixverse
  tasks/                           crawl, extract, site-learn, media-harvest
bin/scrapper                       wrapper script for external consumption
Dockerfile docker-compose.yml      the service as a container
docs/service.md                    running and connecting to the service
docs/hermes.md                     using harvester from Hermes Agent (/harvester)
integrations/hermes/harvester/     Hermes plugin providing the /harvester command
docs/architecture.md               architecture and task-flow diagrams
docs/crawl4ai-guide.md             Crawl4AI reference
profiles/                          cached + hand-written site modules
runs/                              task outputs (gitignored)
legacy/nodejs/                     archived Puppeteer prototype
```

See [architecture and task-flow diagrams](docs/architecture.md), the [service guide](docs/service.md), and the [Hermes guide](docs/hermes.md).

References: [Crawl4AI docs](https://docs.crawl4ai.com/) ·
[installation](https://docs.crawl4ai.com/core/installation/) ·
[quickstart](https://docs.crawl4ai.com/core/quickstart/)
