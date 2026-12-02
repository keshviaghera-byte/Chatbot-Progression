# Learning guides

This folder teaches how the AI business assistant works and why it is built this way, one guide per version, so you can follow the project as it grew.

| Guide | Covers | State of the code it describes |
|---|---|---|
| [**V1: the chat assistant**](v1/README.md) | Foundations: LLM APIs, streaming, the provider layer, the backend, database, auth, the chat pipeline, context budgets, the frontend, testing, Docker | Frozen at git tag `v1.0` |
| [**V2: documents and RAG**](v2/README.md) | What V2 added and changed: ingestion, vector search, cited answers, the admin area and roles, security hardening, the Docker-first workflow | Git tag `v2.0` |
| [**V3: advanced RAG and evaluation**](v3/v3-advanced-rag-guide.md) | Measuring retrieval and answers, hybrid search, reranking, query rewriting, selection and compression. V3.5 puts each of them behind a switch in Admin → RAG pipeline and runs the same evaluations from Admin → Evaluations (`docs/v3.5-acceptance.md`) | `main` (no tag yet) |
| [**V4: tool use**](v4/README.md) | 15 chapters + glossary: how tool calling works, designing tools, the bounded loop, validation and permissions, human approval, prompt injection and the threat model, frontend, admin, evaluating and testing tool use, a rebuild roadmap, 18 lessons learned, and tool use in the real world (MCP, agent frameworks, real integrations). A 20-minute [quick tour](v4/v4-tool-use-guide.md) too | `main` (no tag yet) |
| [**V5: memory and personalisation**](v5/README.md) | History vs memory, what may never be stored, probing, extraction, relevance retrieval and calibration, correction and Undo, consent and deletion, memory poisoning, measuring memory, lessons and real-world memory systems | `main` (no tag yet) |
| [**V6: optimisation and production readiness**](v6/README.md) | Measuring first, P50/P95/P99, load testing, finding the real bottleneck, optimising with a quality gate, model routing and fallback, cost per task, fault tests, whole-app security tests, deploy/rollback, tested backups, lessons and real-world practice | `main` (no tag yet) |

## How to use them

```mermaid
flowchart LR
    V1["V1 guide<br/>(15 chapters + glossary)"] --> V2["V2 guide<br/>(9 chapters + glossary)"]
    V2 --> V3["V3 guide<br/>(advanced RAG + evaluation)"]
    V3 --> V4["V4 guide<br/>(15 chapters + glossary)"]
    V4 --> V5["V5 guide<br/>(memory)"]
    V5 -.-> NEXT["V6 guide<br/>(when V6 is built)"]
```

- **Read V1 first.** V2 builds on it and doesn't repeat it.
- **V1 is a snapshot.** A few V1 statements are no longer true (the prompt order, the schema, the security "not yet" list). [V2 chapter 01](v2/01-what-changed-since-v1.md) lists every one, so start V2 there.
- **Code pointers are pinned** to the version's git tag, so line numbers always match the guide you're reading. The function name is always given, so you can find the same code today by searching for it.

Each new version gets its own folder (`v3/`, …), and earlier guides stay as they were.
