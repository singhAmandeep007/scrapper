# Running harvester as a service

harvester runs as a local service that other programs drive: agents over MCP, n8n or any app over REST, and scripts over the CLI.
All of them use the same task inputs (`src/harvester/inputs.py`), so a field means the same thing everywhere.

| Caller | Connect with | Start |
|---|---|---|
| Agent spawning a process (Hermes, Claude Code, Claude Desktop) | MCP over stdio | `bin/scrapper mcp` |
| Agent or n8n MCP Client node over the network | MCP over HTTP at `/mcp` | `harvest serve` or Docker |
| n8n HTTP Request node, any app | REST at `/v1/...` | `harvest serve` or Docker |
| Shell scripts | CLI with `--json` | `bin/scrapper --json <task> ...` |

## Start it

### In a terminal

```bash
poetry run harvest serve                 # http://127.0.0.1:8420, docs at /docs
poetry run harvest serve --port 8765
```

It binds `127.0.0.1` by default.
Binding any other address requires `HARVEST_API_KEY`; the server refuses to start without one.

### As an MCP server over stdio

```bash
bin/scrapper mcp
```

The MCP client launches this itself, so you never run it by hand.
`bin/scrapper` works from any working directory: `.env`, `runs/` and `profiles/` resolve against the project (see `harvest_home` in `src/harvester/config.py`, overridable with `HARVEST_HOME`).

### In Docker

```bash
echo "HARVEST_API_KEY=$(openssl rand -hex 32)" >> .env
docker compose up -d --build
curl http://127.0.0.1:8420/healthz
```

- The port is published on host loopback only (`127.0.0.1:8420`).
- Set `HARVEST_LOCAL_RUNS_DIR` in `.env` to the absolute host path of `runs/`, so `local_path` in job results points at files on your machine rather than inside the container.
- `runs/` and `profiles/` are bind-mounted, so outputs and logins are shared with the host.
- Ollama on the host is reached at `host.docker.internal:11434`.
- The compose network is named `harvester`, so other compose projects can join it (see [From other containers](#from-other-containers)).

## Security

- Every route except `/healthz` and the API docs needs `Authorization: Bearer $HARVEST_API_KEY` when a key is set. This includes `/mcp`.
- A Host-header allowlist (`HARVEST_ALLOWED_HOSTS`) blocks DNS-rebinding attacks from web pages in your browser.
  The default list covers `localhost`, `127.0.0.1`, `host.docker.internal` and `harvester`.
- Request bodies are validated strictly.
  Unknown fields are rejected, and no API input can read or write arbitrary server paths.
- Job file downloads are confined to the job's folder.
- Site sessions and secrets are stored under `profiles/auth/` with mode `0600` and are never returned by the API.

## Jobs

A job is its task folder, `runs/<id>/`.
Its `manifest.json` holds the status, so jobs survive restarts and CLI runs appear in listings too.

Statuses: `queued` -> `running` -> `ok` | `error` | `cancelled`.
At most `HARVEST_MAX_CONCURRENT_JOBS` jobs run at once (default 2, because each one drives a browser); the rest wait in `queued`.
A job running longer than `HARVEST_JOB_TIMEOUT` seconds (default 1800) is stopped and recorded as `error`.
If the service stops mid-job, the job is marked `error` ("interrupted") on the next start.

## REST API

Interactive docs and the OpenAPI spec are at `/docs` and `/openapi.json`.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/v1/jobs/{task}` | Start a job. The body is that task's input. `?wait=N` holds the response up to N seconds; `?callback_url=` is POSTed the finished job. |
| `GET` | `/v1/jobs` | Recent jobs (`?limit=&status=&task=`) |
| `GET` | `/v1/jobs/{id}` | Status and results; `?wait=N` long-polls |
| `POST` | `/v1/jobs/{id}/cancel` | Cancel a queued or running job |
| `POST` | `/v1/jobs/{id}/rerun` | Start a new job from this one's inputs; body `{"overrides": {...}}` |
| `GET` | `/v1/jobs/{id}/files` | List the job's files (`?pattern=media/*`) |
| `DELETE` | `/v1/jobs/{id}` | Delete a finished job's folder |
| `GET` | `/v1/jobs/{id}/files/{path}` | Download a produced file |
| `GET` | `/v1/tasks` | Tasks and their input JSON schemas |
| `GET` | `/v1/sites` | Site adapters and whether each is logged in |
| `PUT` | `/v1/sites/{name}/auth` | Store a login session and/or secrets |
| `DELETE` | `/v1/sites/{name}/auth` | Forget them |
| `GET` | `/healthz` | Liveness (no auth) |

Tasks are `crawl`, `extract`, `site-learn`, `media-harvest` and `news`.
Job routes return `202` while the job is queued or running, and `200` once it has finished.

```bash
export H="Authorization: Bearer $HARVEST_API_KEY"

# Short job: wait for the result in one call
curl -s -H "$H" -H 'content-type: application/json' \
  -d '{"query": "Nvidia earnings", "limit": 5}' \
  "http://127.0.0.1:8420/v1/jobs/news?wait=60"

# Long job: start it, then poll
curl -s -H "$H" -H 'content-type: application/json' \
  -d '{"url": "https://ncs.io/music", "query": "electronic", "match": "order", "limit": 3, "max_pages": 1, "max_depth": 0}' \
  http://127.0.0.1:8420/v1/jobs/media-harvest
curl -s -H "$H" "http://127.0.0.1:8420/v1/jobs/<id>?wait=120"
```

### The job view

REST responses, MCP tool results and callbacks all use the same shape (`job_view` in `src/harvester/service/views.py`):

```json
{
  "id": "media-harvest-ncs-electronic-20261010-081237",
  "task": "media-harvest",
  "status": "ok",
  "summary": "Harvested 2 audio(s) for 'electronic' ...",
  "error": null,
  "data": {"downloaded": 2, "candidates": 14},
  "media": [
    {
      "path": "media/000.mp3",
      "url": "http://127.0.0.1:8420/v1/jobs/<id>/files/media/000.mp3",
      "local_path": "/.../runs/<id>/media/000.mp3",
      "resource_uri": "harvester://jobs/<id>/files/media/000.mp3",
      "kind": "audio", "content_type": "audio/mpeg", "bytes": 4192174,
      "score": 1.0, "source_url": "https://...", "page_url": "https://ncs.io/music"
    }
  ],
  "extractions": [{"path": "...", "url": "...", "local_path": "..."}],
  "pages": [{"url": "...", "success": true, "markdown": {"path": "pages/000.md", "url": "...", "local_path": "..."}}],
  "manifest": {"path": "manifest.json", "url": "...", "local_path": "..."},
  "log": {"path": "run.log", "url": "...", "local_path": "..."}
}
```

- `url` is for callers that reach the service over HTTP, and needs the bearer token.
  It is built from the address the caller used, so Hermes on the host gets `http://127.0.0.1:8420/...` while a container gets `http://harvester:8420/...`.
  Callbacks use the address of whoever submitted the job; `HARVEST_PUBLIC_URL` is the fallback when there is no request (stdio).
- `local_path` is for callers on the same machine (host path from `HARVEST_LOCAL_RUNS_DIR` when the service runs in Docker).

## Site logins and credentials

Gated sites (`pixverse`, `kling`, ...) need a session or a key.
Credentials are keyed by adapter name; `harvest sites` lists the adapters and shows `[logged in]` once a session is set.

1. **Interactive login (recommended).** Run `harvest login <site>` on the host.
   It opens a visible browser, you log in (captcha, 2FA and OAuth included), and the session is saved to `profiles/auth/<site>.json`.
   The Docker service sees it through the bind mount.
2. **Upload a session or secrets** to a running service, e.g. a session captured on another machine:

   ```bash
   curl -s -H "$H" -H 'content-type: application/json' -X PUT \
     -d @<(jq '{storage_state: .}' profiles/auth/pixverse.json) \
     http://127.0.0.1:8420/v1/sites/pixverse/auth

   curl -s -H "$H" -H 'content-type: application/json' -X PUT \
     -d '{"secrets": {"API_KEY": "...", "COOKIE": "session=...; other=..."}}' \
     http://127.0.0.1:8420/v1/sites/<site>/auth
   ```

3. **Environment variables**, which override saved files: `<SITE>_STORAGE_STATE`, `<SITE>_COOKIE`, `<SITE>_API_KEY`, or any `<SITE>_<NAME>`.

Inside an adapter, `self.auth(settings)` returns the browser credentials (session and cookies), and `self.secret(settings, "API_KEY")` returns a named secret for sites called through their API.
Both live in `SiteAdapter` (`src/harvester/sites/base.py`), so a new key- or token-based site needs no credential plumbing.

## MCP

### Tools

| Tool | Purpose |
|---|---|
| `crawl`, `extract`, `media_harvest`, `news`, `site_learn` | Start a job (one per task, same fields as REST). Waits up to `wait_seconds` (default 60). |
| `get_job` | Status and results of a job; `wait_seconds` long-polls a running one |
| `list_jobs` | Recent jobs, filterable by status and task |
| `cancel_job` | Cancel a queued or running job |
| `rerun_job` | Run a past job again, changing only the fields in `overrides` (e.g. `{"limit": 10, "scan": true}`) |
| `list_files` | Every file in a job folder (glob `pattern`, e.g. `media/*`) with size, type and all three locations |
| `read_file` | Text output: page Markdown, extraction JSON, `news.json`, `run.log` |
| `view_media` | A preview of a harvested image, so a vision-capable agent can check it matches |
| `list_sites` | Site adapters and whether each is logged in |

### What a job result contains

Task tools, `get_job` and `rerun_job` return:

1. **A readable summary** (many clients pass only this to the model):
   status, the job folder on this machine, the HTTP and `harvester://` prefixes, every produced file with its `local_path`, and the suggested next calls.
2. **The full job view as JSON**, also sent as structured content.
3. **A resource link per file** (media, extractions, page Markdown, manifest), with its MIME type and size.

Each file is reachable three ways: `local_path` (same machine), `url` (HTTP with the bearer token), and `resource_uri` (MCP resource read).

`next_steps` lists tool calls the agent can make as-is, each with arguments and a reason:

| Situation | Suggested call |
|---|---|
| Job still running | `get_job(job_id, wait_seconds=120)` |
| Images downloaded | `view_media(job_id, index=0)` to check the best match |
| Several files | `list_files(job_id, pattern="media/*")` |
| Pages or extractions produced | `read_file(job_id, path=...)` |
| News fetched | `crawl(url=<top story>)` |
| Media search found nothing | `rerun_job(job_id, overrides={scan, wider max_pages, match="order"})` |
| Gated site without a login | `list_sites`, and ask the user to run `bin/scrapper login <site>` |
| Job failed | `read_file(job_id, path="run.log")`, then `rerun_job` |

### Resources

| URI | Content |
|---|---|
| `harvester://jobs` | Recent jobs (JSON) |
| `harvester://jobs/{job_id}` | One job view (JSON) |
| `harvester://jobs/{job_id}/files/{path}` | Any produced file: text for Markdown/JSON/logs, binary for media (up to 25 MB) |

### Prompts

Ready-made workflows a client can list: `harvest_media(site_url, what, count)`, `summarize_page(url, focus)` and `news_brief(topic, days, stories)`.

### Hermes Agent

For setup, everyday use and troubleshooting, see [hermes.md](hermes.md).
In short, in `~/.hermes/config.yaml`, either let Hermes spawn it:

```yaml
mcp_servers:
  harvester:
    command: /path/to/scrapper/bin/scrapper
    args: ["mcp"]
    timeout: 300
```

or connect to the running service:

```yaml
mcp_servers:
  harvester:
    url: http://127.0.0.1:8420/mcp
    headers:
      Authorization: "Bearer <HARVEST_API_KEY>"
    timeout: 300
```

### Claude Code

```bash
claude mcp add harvester -- /path/to/scrapper/bin/scrapper mcp
```

```bash
claude mcp add --transport http harvester http://127.0.0.1:8420/mcp --header "Authorization: Bearer <HARVEST_API_KEY>"
```

## n8n

### REST (HTTP Request node)

- **Credential:** "Header Auth" with name `Authorization` and value `Bearer <HARVEST_API_KEY>`.
- **Short jobs:** `POST {{base}}/v1/jobs/news?wait=120` with a JSON body. The result arrives in one node.
  Raise the node's timeout above `wait`.
- **Long jobs:** start them without blocking and resume when they finish.
  1. HTTP Request: `POST {{base}}/v1/jobs/media-harvest?callback_url={{ $execution.resumeUrl }}`
  2. Wait node: "Resume: On Webhook Call", method POST.
     The job view arrives as the webhook body.
- **Downloading files:** another HTTP Request node on `{{ $json.media[0].url }}` with "Response Format: File".

### MCP (AI Agent node)

Add an "MCP Client Tool" to the agent, with endpoint `{{base}}/mcp`, transport "HTTP Streamable", and Bearer auth using the same key.

### Base URL from n8n

| n8n runs | harvester runs | `{{base}}` |
|---|---|---|
| in Docker | in Docker (this compose file) | `http://harvester:8420`, after joining the network below |
| in Docker | on the host (`harvest serve`) | `http://host.docker.internal:8420` (Docker Desktop; on Linux also set `HARVEST_HOST=0.0.0.0` and an API key) |
| on the host | anywhere | `http://127.0.0.1:8420` |

## From other containers

Join the `harvester` network in the other project's compose file:

```yaml
services:
  n8n:
    # ...
    networks: [default, harvester]

networks:
  harvester:
    external: true
```

Then call `http://harvester:8420` with the bearer token.
File links in job views are built from that address, so they resolve from those containers.

## Configuration

All settings are environment variables; see `.env.example` for the full list.

| Variable | Default | Meaning |
|---|---|---|
| `HARVEST_API_KEY` | unset | Bearer token. Required off loopback and in Docker. |
| `HARVEST_HOST` / `HARVEST_PORT` | `127.0.0.1` / `8420` | Bind address |
| `HARVEST_PUBLIC_URL` | `http://<host>:<port>` | Fallback base for file links (stdio MCP) |
| `HARVEST_LOCAL_RUNS_DIR` | unset | Host path of `runs/` for `local_path` when running in Docker |
| `HARVEST_ALLOWED_HOSTS` | localhost, Docker names | Accepted Host headers; `*` accepts any |
| `HARVEST_MAX_CONCURRENT_JOBS` | `2` | Jobs that run at once |
| `HARVEST_JOB_TIMEOUT` | `1800` | Seconds before a running job is aborted |
| `HARVEST_HOME` | project dir | Where `.env` is read from and relative paths resolve |
