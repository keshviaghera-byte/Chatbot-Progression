# 01 · What changed since V1

The V1 guide ([`../v1/`](../v1/README.md)) is a frozen picture of the chat app. Most of it still holds: the provider layer, streaming, sessions, the chat pipeline's failure handling, the frontend chat state machine. This chapter lists **what V2 added**, and, more importantly, **which V1 statements are no longer true**, so you don't learn something outdated.

> Pointers in the V2 guide open the code at git tag `v2.0` (end of V2). The repository is private: sign in to GitHub, or read files locally with `git show v2.0:<path>`.

---

## 1.1 The big picture, updated

V1 had four parts: frontend, backend, database, AI provider. V2 adds file storage, a background ingestion pipeline and a local embedding model, all inside the same backend process:

```mermaid
flowchart LR
    U([Customer or admin]) <--> W["<b>web</b><br/>nginx + React<br/>(CSP, upload limits)"]
    W <-->|"/api (SSE, multipart)"| A
    subgraph API["<b>api</b> container (one process)"]
        A["FastAPI<br/>routes, auth, roles"]
        RUN["ingestion runner<br/>(asyncio loop)"]
        EMB["embedding model<br/>bge-small, in memory"]
        X["extractor<br/>(sandboxed subprocess)"]
        A --- EMB
        RUN --- EMB
        RUN --> X
    end
    A <-->|SQL + vectors| D[("<b>db</b><br/>Postgres 16 + pgvector")]
    RUN <--> D
    A <--> F[["<b>uploads</b> volume<br/>stored files"]]
    RUN <--> F
    A <-->|HTTPS| G["Groq API"]
```

| New part | Job | Chapter |
|---|---|---|
| **uploads volume** | Holds the original files (company documents and customer attachments) | [02](02-documents-and-ingestion.md) |
| **Ingestion runner** | Turns a file into searchable chunks in the background | [02](02-documents-and-ingestion.md) |
| **Embedding model** | Turns text into vectors, offline, inside the API | [02](02-documents-and-ingestion.md), [03](03-retrieval-and-answers.md) |
| **Admin area** | Knowledge base, settings, users, usage, gaps, audit | [04](04-admin-area.md) |

Two kinds of user now exist: **admins** (run the business) and **customers** (chat). Admins can't read customers' chats or files.

---

## 1.2 V1 statements that are no longer true

| V1 chapter | V1 said | Since V2 |
|---|---|---|
| [v1/01](../v1/01-big-picture.md) | "Four parts"; "no separate vector database" | Still no separate vector database (pgvector inside Postgres), but there are now files, a job runner and an embedding model (above) |
| [v1/02](../v1/02-foundations-and-tooling.md) | Run Python with uv on your computer | **Docker-first:** everything (run, tests, migrations, checks) runs in containers through `scripts/dev.sh` / `dev.ps1`. Host Python isn't needed ([07](07-docker-and-testing.md)) |
| [v1/06](../v1/06-backend-skeleton.md) | Lifespan opens the DB and the provider | Lifespan also loads runtime settings, the embedding model, the ingestion runner and the model switcher ([`main.py:64` `create_app`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/main.py#L64)). `/health/ready` also reports the embedder and the runner. |
| [v1/07](../v1/07-database.md) | 5 tables; "pgvector will add vector search in V2" | 14 tables: organisations, memberships (roles), app settings, audit events, documents, document pages, document chunks (with a `vector(384)` column and an HNSW index), message sources, knowledge gaps (§1.3) |
| [v1/08](../v1/08-auth-and-security.md) | "Not protected yet": no roles, open registration, prompt injection is harmless | Roles with `/api/admin/*` guarded (403); sign-up can be closed; first admins are reserved via `ADMIN_EMAILS`; disabling a user cuts their sessions. Prompt injection matters now, and is defended ([05](05-security-in-v2.md)) |
| [v1/09](../v1/09-chat-pipeline.md) | Prepare → generate → finalise | Prepare now also **retrieves evidence** (and may wait for a file); generate ends with a **citation check** and a `citations` event; finalise saves the sources and maybe a knowledge gap ([03](03-retrieval-and-answers.md)) |
| [v1/10](../v1/10-context-and-memory.md) | Prompt = system prompt + summary + history + message; budget `CONTEXT_BUDGET_TOKENS` 3000 from `.env` | Prompt = **composed system message** (business instructions, customer preferences, support contact, platform rules last) + summary + **evidence** + history + message. The budget is set in **Admin → Settings** and spent in a fixed order ([03](03-retrieval-and-answers.md)) |
| [v1/11](../v1/11-frontend.md) | Routes `/`, `/c/:id`, login, register | Also `/files` and `/admin/*` (guarded); attachments, citation chips, a source panel ([06](06-frontend-in-v2.md)) |
| [v1/12](../v1/12-testing.md) | 101 backend + 10 e2e tests | 250 backend + 21 e2e; a fake embedder; generated PDF fixtures; e2e on a separate Docker stack that fails on any CSP violation ([07](07-docker-and-testing.md)) |
| [v1/13](../v1/13-docker-and-operations.md) | Single-stage image; one compose file; doctor checks config, DB, provider | Multi-stage image with the model baked in; dev, tests and e2e compose setups; an `uploads` volume; a strict CSP; the doctor also checks pgvector, HNSW, admins, storage and the embedder ([07](07-docker-and-testing.md)) |

---

## 1.3 The schema, updated

```mermaid
erDiagram
    ORGANIZATIONS ||--o{ MEMBERSHIPS : has
    USERS ||--o| MEMBERSHIPS : "role: admin | customer"
    ORGANIZATIONS ||--o| APP_SETTINGS : "runtime settings (JSONB, version)"
    USERS ||--o{ AUDIT_EVENTS : "acted"
    USERS ||--o{ CONVERSATIONS : owns
    CONVERSATIONS ||--o{ MESSAGES : contains
    DOCUMENTS ||--o{ DOCUMENT_PAGES : "extracted text"
    DOCUMENTS ||--o{ DOCUMENT_CHUNKS : "searchable pieces"
    CONVERSATIONS ||--o{ DOCUMENTS : "customer files (kind=attachment)"
    MESSAGES ||--o{ MESSAGE_SOURCES : "cited evidence"
    DOCUMENT_CHUNKS ||--o{ MESSAGE_SOURCES : "points to"
    DOCUMENTS {
        uuid id PK
        string kind "knowledge_base | attachment"
        uuid owner_user_id "customer files only"
        uuid conversation_id "customer files only"
        string status "queued|processing|indexed|failed"
        string job_kind "index|reindex|model_switch"
        int claim_token "fencing"
        jsonb index_config "chunker + model used"
    }
    DOCUMENT_CHUNKS {
        uuid document_id FK
        string kind "copied for filtering"
        uuid owner_user_id "copied for filtering"
        vector embedding "384 numbers"
        string embedding_model
        int page_start
        int page_end
    }
```

Read the classes in [`db/models.py`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/db/models.py): `Organization` (line 80), `Membership` (90), `AppSettings` (110), `AuditEvent` (127), `Document` (253), `DocumentPage` (340), `DocumentChunk` (357), `MessageSource` (393), `KnowledgeGap` (424). `users`, `llm_calls` and the others from V1 are still there; `llm_calls` gained a `kind` column (`chat` or `summary`) and a `rejected` status for requests refused by the daily limit, so the dashboard can count limit hits.

**Why copy `kind` and `owner_user_id` onto every chunk?** So a search filters chunks directly, in one query, without joining documents. The access rule lives in the `WHERE` clause of the search itself ([03](03-retrieval-and-answers.md)).

---

## 1.4 How V2 was built

```mermaid
timeline
    title Build order of V2 (docs/v2-architecture.md §21)
    Step 0 : Docker tooling : multi-stage image, e2e stack, dev.sh
    Step 1 : Admin foundation : roles, runtime settings, audit
    Step 2 : Usage and limits : daily token limit, usage report
    Step 3 : Documents and uploads : streamed uploads, storage, quotas
    Step 4 : Ingestion : sandbox, chunking, embeddings, job runner
    Step 5 : Retrieval and answers : search, prompt, citations, gaps
    Step 6 : Admin UI : knowledge base, settings, usage dashboard
    Step 7 : Customer UI : attachments, citation chips, CSP
    Step 8 : Wrap-up : model switch, doctor, docs, acceptance
```

The same principle as V1: each step only depends on the ones before it, and each one ended with all tests passing and a merged pull request. Before any code, V2 had a long design phase (`docs/v2-architecture.md`, decisions #30–#55 in `docs/decisions.md`). That's where most of the "why" lives.

**Next:** [02 · Documents and ingestion →](02-documents-and-ingestion.md)
