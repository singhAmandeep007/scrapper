# Using harvester from Hermes Agent

harvester runs in [Hermes Agent](https://hermes-agent.nousresearch.com/) **only when you type `/harvester`**.
The `/harvester` command comes from a Hermes plugin in this repo (`integrations/hermes/harvester/`).
It calls the harvester service directly: the model is not involved, it works even when your model provider is down, and Hermes never scrapes on its own.

For the service itself (REST API, Docker, n8n), see [service.md](service.md).

## How it fits together

```text
you: /harvester media https://www.lummi.ai/ cat in a hat
        │
        ▼
Hermes plugin (integrations/hermes/harvester) ── REST ──> harvester (Docker, 127.0.0.1:8420) ──> websites
        │                                                        │
        ◄────────── status, files, folder, next commands ────────┘
                                                files: runs/<job-id>/ in the configured data directory
```

## Setup (one time)

### 1. Start harvester

```bash
cd /path/to/your/scrapper/checkout
echo "HARVEST_API_KEY=$(openssl rand -hex 32)" >> .env      # skip if .env already has one
echo "HARVEST_LOCAL_RUNS_DIR=$PWD/runs" >> .env             # so paths point at files on this machine
docker compose up -d --build
curl http://127.0.0.1:8420/healthz
```

The container restarts on its own whenever Docker Desktop is running.

### 2. Install the plugin

Link it from the repo, so `git pull` updates it:

```bash
ln -sfn "$(pwd)/integrations/hermes/harvester" ~/.hermes/plugins/harvester
hermes plugins validate ~/.hermes/plugins/harvester
```

Add the service details to `~/.hermes/.env`. The key is the `HARVEST_API_KEY` value from the scrapper `.env`:

```bash
HARVESTER_API_KEY=<HARVEST_API_KEY from the scrapper .env>
HARVESTER_URL=http://127.0.0.1:8420
```

Then enable it:

```bash
hermes plugins enable harvester
```

### 3. Keep the model away from harvester

If `~/.hermes/config.yaml` has a `harvester` entry under `mcp_servers`, disable it so harvester's tools are not offered to the model:

```yaml
mcp_servers:
  harvester:
    enabled: false   # harvester runs only via the /harvester plugin command
```

`hermes mcp list` should show it as `disabled`.

### 4. Check it

Start `hermes` and type:

```text
/harvester status
```

You should see `harvester 0.2.0 at http://127.0.0.1:8420 is up ...; API key: set`.

### 5. Log in to gated sites (optional)

Some sites only show content to logged-in users (`pixverse`, `kling`).
Log in once on your machine; the container picks up the saved session:

```bash
cd /path/to/your/scrapper/checkout
bin/scrapper login pixverse
```

`/harvester sites` shows which sites are logged in.

## Commands

Type `/harvester help` for this list and `/harvester help <task>` (e.g. `help media`) for every flag of a task.

### Tasks

A task starts a job and waits up to `--wait` seconds (default 25).
If the job isn't finished by then, you get its id and a `/harvester job <id> --wait 60` command to pick it up.

| Command | Does |
|---|---|
| `/harvester media <url> <what to find> [flags]` | Find and download media matching the description |
| `/harvester crawl <url> [--vision]` | Save one page as Markdown |
| `/harvester extract <url> <instruction> --provider ollama` | Pull structured data from a page with an LLM |
| `/harvester news <topic> [--since-days N] [--limit N]` | Recent headlines for a topic |
| `/harvester learn <url> [what you'll look for]` | Study a site once and cache how to search it |

Useful `media` flags:

| Flag | Meaning |
|---|---|
| `--limit N` | How many items to download (default 20) |
| `--kind image\|video\|audio` | Media type (default: the site's usual one) |
| `--match order` | Take the first N items in page order instead of keyword matching |
| `--scan` | Scroll the page first so lazy-loaded media appears (needed for sites like Pexels) |
| `--max-pages N`, `--max-depth N` | How far to crawl |
| `--site NAME`, `--type FACET` | Force a site adapter; a site-specific facet (Lummi: `photo`, `illustration`, `3d`, `all`) |

### Jobs and results

| Command | Does |
|---|---|
| `/harvester job <id> [--wait N]` | Status, files, folder, and what to do next |
| `/harvester jobs [N] [--status ok] [--task media-harvest]` | Recent jobs |
| `/harvester files <id> ['media/*']` | Every file in the job with type and size |
| `/harvester read <id> <path> [--max N]` | Print a text file: `pages/000.md`, `news.json`, `run.log` |
| `/harvester open <id> [path]` | Open the job folder, or one file, in Finder / Preview |
| `/harvester rerun <id> [--field value ...]` | Run a job again, changing only what you pass (e.g. `--limit 10 --scan`) |
| `/harvester cancel <id>` | Stop a running job |
| `/harvester sites` | Site adapters and their login state |
| `/harvester status` | Is the service reachable, and is the key set? |

### Examples

```text
/harvester media https://ncs.io/music electronic --limit 3 --match order
/harvester media https://www.lummi.ai/ cat in a hat --limit 4 --type illustration
/harvester news Nvidia earnings --since-days 3 --limit 5
/harvester crawl https://docs.crawl4ai.com/core/quickstart/
/harvester job media-harvest-lummi-cat-in-a-hat-20261010-110707 --wait 60
/harvester rerun media-harvest-lummi-cat-in-a-hat-20261010-110707 --limit 10 --scan
```

## What a result looks like

```text
✔ media-harvest media-harvest-lummi-cat-in-a-hat-20261010-110707: ok
Harvested 2 image(s) for 'cat in a hat' (job media-harvest-lummi-cat-in-a-hat-20261010-110707)
Folder: <scrapper-checkout>/runs/media-harvest-lummi-cat-in-a-hat-20261010-110707
Files (3):
  media/000.png            image/png  2.4 MB
  media/001.png            image/png  1.8 MB
  pages/000.md             text/markdown
Next:
  /harvester open media-harvest-lummi-cat-in-a-hat-20261010-110707 media/000.png
      look at the top-ranked image to check it matches the request
  /harvester files media-harvest-lummi-cat-in-a-hat-20261010-110707 'media/*'
      browse every downloaded file with its size and location
  /harvester open media-harvest-lummi-cat-in-a-hat-20261010-110707
      open the folder
```

The **Next** commands come from the service, so they adapt to the job:

| Situation | Suggested command |
|---|---|
| Job still running | `/harvester job <id> --wait 120` |
| Images downloaded | `/harvester open <id> media/000.png` |
| Pages or data produced | `/harvester read <id> <path>` |
| News fetched | `/harvester crawl <top story url>` |
| Media search found nothing | `/harvester rerun <id> --scan --max-pages 40 --match order` |
| Gated site without a login | `/harvester sites`, then `bin/scrapper login <site>` |
| Job failed | `/harvester read <id> run.log`, then `/harvester rerun <id>` |

## Where the results are

Every job writes to one folder and nowhere else; files are never copied elsewhere by the service:

```text
<scrapper-checkout>/runs/<job-id>/
  media/        downloaded files + <n>.meta.json (source url, page, match score)
  pages/        crawled pages as Markdown (and screenshots)
  extractions/  structured data; news jobs write news.json at the top level
  manifest.json the index of everything the job did
  run.log       step-by-step log
```

Running the same search again creates a new job folder with its own downloads.

## How the plugin works

- **Code:** `integrations/hermes/harvester/__init__.py` (standard library only), manifest in `plugin.yaml`.
- **Registration:** `register(ctx)` registers one slash command, `/harvester`, and no agent tools.
- **Flags:** built at runtime from the service's input schemas (`GET /v1/tasks`), so new harvester fields show up without changing the plugin.
- **Next commands:** the service's `next_steps` (named after MCP tools), translated into `/harvester` subcommands.
- **Output:** command output is shown to you; it is not added to the model's conversation.

## Updating

```bash
cd /path/to/your/scrapper/checkout
git pull && docker compose up -d --build
```

The plugin is a symlink into the repo, so it updates with `git pull`; start a new Hermes session to load the new version.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `/harvester` is not a known command | Plugin not enabled, or the session started before enabling | `hermes plugins list`; `hermes plugins enable harvester`; start a new session |
| `harvester isn't reachable at http://127.0.0.1:8420` | The container is down | `docker compose up -d` in the scrapper folder |
| `harvester rejected the API key` | `HARVESTER_API_KEY` in `~/.hermes/.env` differs from the scrapper `.env` | Copy `HARVEST_API_KEY` across, start a new session |
| `Not found` with the right port | Another program owns the port | `lsof -nP -iTCP:8420 -sTCP:LISTEN`; change `HARVEST_DOCKER_PORT` and `HARVESTER_URL` |
| `open` says the path is not on this machine | `HARVEST_LOCAL_RUNS_DIR` not set | Add it to the scrapper `.env`, then `docker compose up -d` |
| A gated site returns nothing | No login session | `bin/scrapper login <site>` |
| The model still calls harvester tools | The MCP entry is enabled | Set `enabled: false` under `mcp_servers.harvester` |

The service log is `docker logs harvester`; each job's own log is `runs/<job-id>/run.log`.

## Letting the model use harvester too (optional)

If you later want Hermes to call harvester on its own, set `enabled: true` on the `mcp_servers.harvester` entry.
The MCP setup, tools, resources and prompts are described in [service.md](service.md#mcp).
The `/harvester` command keeps working either way.
