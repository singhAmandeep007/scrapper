"""MCP prompts: ready-made workflows an agent (or its user) can pick from a list.

Each prompt returns instructions that chain the harvester tools in the right
order, so a user can say "harvest media" in Hermes and get a sensible plan.

    register_prompts(server)
"""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer


def register_prompts(server: MCPServer) -> None:
    @server.prompt(title="Harvest media from a site")
    def harvest_media(site_url: str, what: str, count: str = "5") -> str:
        """Find and download media matching a description from a website, then check the results."""
        return f"""Download {count} media item(s) matching "{what}" from {site_url}.

1. Call list_sites. If an adapter covers {site_url} and shows authenticated: false while
   it has a login_url, stop and ask the user to run `bin/scrapper login <site>` first.
2. Call media_harvest with url="{site_url}", query="{what}", limit={count}. Use
   match="order" only if the user wants "the first N"; otherwise keep keyword matching.
3. If the job is still running, follow next_steps (get_job with wait_seconds).
4. For images, call view_media on the top results and drop any that don't match.
5. Reply with each kept file's local_path (and source_url), and the job folder.
   If nothing was found, follow the rerun_job suggestion in next_steps once."""

    @server.prompt(title="Summarise a web page")
    def summarize_page(url: str, focus: str = "the main points") -> str:
        """Crawl a page and summarise it."""
        return f"""Summarise {url}, focusing on {focus}.

1. Call crawl with url="{url}".
2. Call read_file with the job's pages/000.md (it is in next_steps).
3. Write a concise summary from that Markdown, citing {url}, and say where the
   full Markdown is saved (its local_path)."""

    @server.prompt(title="News brief")
    def news_brief(topic: str, days: str = "7", stories: str = "5") -> str:
        """Fetch recent news on a topic and write a short brief."""
        return f"""Write a news brief on "{topic}" from the last {days} day(s).

1. Call news with query="{topic}", since_days={days}, limit={stories}.
2. Call read_file with path="news.json" for that job.
3. For the one or two most important stories, call crawl on their url and
   read_file their pages/000.md for detail.
4. Write a brief: one line per story (title, source, date, why it matters), with links."""
