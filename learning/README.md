# Learning guides

This folder teaches how the AI business assistant works and why it is built this way, one guide per version, so you can follow the project as it grew.

| Guide | Covers | State of the code it describes |
|---|---|---|
| [**V1: the chat assistant**](v1/README.md) | Foundations: LLM APIs, streaming, the provider layer, the backend, database, auth, the chat pipeline, context budgets, the frontend, testing, Docker | Frozen at git tag `v1.0` |
| [**V2: documents and RAG**](v2/README.md) | What V2 added and changed: ingestion, vector search, cited answers, the admin area and roles, security hardening, the Docker-first workflow | Git tag `v2.0` |

## How to use them

```mermaid
flowchart LR
    V1["V1 guide<br/>(15 chapters + glossary)"] --> V2["V2 guide<br/>(9 chapters + glossary)"]
    V2 -.-> NEXT["V3 guide<br/>(when V3 is built)"]
```

- **Read V1 first.** V2 builds on it and doesn't repeat it.
- **V1 is a snapshot.** A few V1 statements are no longer true (the prompt order, the schema, the security "not yet" list). [V2 chapter 01](v2/01-what-changed-since-v1.md) lists every one, so start V2 there.
- **Code pointers are pinned** to the version's git tag, so line numbers always match the guide you're reading. The function name is always given, so you can find the same code today by searching for it.

Each new version gets its own folder (`v3/`, …), and earlier guides stay as they were.
