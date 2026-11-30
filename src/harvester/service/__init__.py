"""The harvester as a long-running local service.

  * ``runner``  - run one task to completion (shared by CLI, REST, MCP)
  * ``jobs``    - the job manager: queue, concurrency limit, cancel, callbacks
  * ``views``   - the JSON shape a job is reported in
  * ``api``     - REST API (FastAPI), with the MCP endpoint mounted at ``/mcp``
  * ``mcp``     - MCP tools, served over HTTP (inside ``api``) or stdio

Start it with ``harvest serve`` (REST + MCP over HTTP) or ``harvest mcp`` (stdio).
"""
