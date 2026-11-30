# Architecture

The CLI, REST API, and MCP interfaces share the same task inputs and execution path.
The service adds background-job management around the same runner used by the CLI.

## Components

```mermaid
flowchart LR
    User[User or automation]
    CLI[CLI]
    REST[REST API]
    MCP[MCP server]
    Inputs[Shared task input models]
    Jobs[Background job manager]
    Runner[Shared task runner]
    Registry[Task registry]
    Tasks[Registered tasks]
    Crawl[Crawl4AI browser crawler]
    LLM[Optional LLM providers]
    Sites[Websites and site adapters]
    Output["runs/<task-id>/"]

    User --> CLI
    User --> REST
    User --> MCP
    CLI --> Inputs
    REST --> Inputs
    MCP --> Inputs
    REST --> Jobs
    MCP --> Jobs
    CLI --> Runner
    Jobs --> Runner
    Runner --> Registry --> Tasks
    Tasks --> Crawl
    Tasks -. optional .-> LLM
    Crawl <--> Sites
    Tasks --> Output
    Runner --> Output
```

## Task lifecycle

Each task writes its specification, manifest, logs, and outputs to its own folder.
The manifest records the final status and links to the generated files.

```mermaid
sequenceDiagram
    actor Caller
    participant Interface as CLI, REST, or MCP
    participant Runner as Shared runner
    participant Task as Registered task
    participant Crawler as Crawl4AI
    participant Folder as Task output folder

    Caller->>Interface: Submit task input
    Interface->>Runner: Validate and resolve input
    Runner->>Folder: Create folder, task.json, initial manifest
    Runner->>Task: Execute selected task
    Task->>Crawler: Crawl requested page or site
    Crawler-->>Task: Pages and media metadata
    Task->>Folder: Save results and provenance
    Task-->>Runner: Summary and task data
    Runner->>Folder: Record final status in manifest
    Runner-->>Interface: Status, summary, and output locations
    Interface-->>Caller: Result
```
