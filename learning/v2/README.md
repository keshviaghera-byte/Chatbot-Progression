# Learning guide, V2: documents and RAG

V2 turned the chat assistant into a business assistant that **answers from documents**: the company's knowledge base, uploaded by admins, and files customers attach to their chats. It added an admin area, roles, a new prompt structure, background ingestion, vector search, verified citations and a round of security hardening.

This guide **builds on the V1 guide** ([`../v1/`](../v1/README.md)). It doesn't repeat what V1 explains (streaming, sessions, the provider layer…). It explains what's new, and corrects the V1 statements that are no longer true.

**How it teaches** (same as V1):
- Diagrams and plain language rather than copied code.
- Small generic examples (not from this project) where an idea needs code.
- Pointers into the real code, to read the actual implementation.

## How to read the pointers

A reference looks like this: [`search.py:122` `search_knowledge_base`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/retrieval/search.py#L122)

- The link opens the file at that line **as it was at the end of V2** (git tag `v2.0`), so line numbers always match. The repository is private: sign in to GitHub, or read files locally with `git show v2.0:backend/app/retrieval/search.py`.
- The function or class name is always given too, so you can find it in today's code by searching for the name.
- Diagrams are Mermaid. GitHub renders them; in VS Code use *Markdown Preview Mermaid Support*.

---

## Chapters

| # | Chapter | You will understand |
|---|---|---|
| 01 | [What changed since V1](01-what-changed-since-v1.md) | The new architecture and schema, and **which V1 statements are now wrong**. Read this first |
| 02 | [Documents and ingestion](02-documents-and-ingestion.md) | Safe uploads, the extraction sandbox, cleaning, chunking, embeddings, the job runner, re-index and replace |
| 03 | [Retrieval and answers](03-retrieval-and-answers.md) | pgvector and HNSW, the threshold, the evidence prompt and budget, honest "not found", verified citations, a worked example |
| 04 | [The admin area](04-admin-area.md) | Roles and the first admin, runtime settings, the audit log, usage and limits, the safe embedding-model switch |
| 05 | [Security in V2](05-security-in-v2.md) | Upload hardening, the sandbox, prompt injection, safe rendering and CSP, privacy |
| 06 | [The frontend in V2](06-frontend-in-v2.md) | Attachments, the held message, citation chips, the accessible source panel, the admin pages |
| 07 | [Docker-first workflow and testing](07-docker-and-testing.md) | `dev.sh`, the images and compose setups, the e2e stack, how V2 is tested, the extended self-check |
| 08 | [Rebuild roadmap for V2](08-rebuild-roadmap.md) | Stages 13–21, continuing V1's plan, with checkpoints |
| 09 | [Lessons learned in V2](09-lessons-learned.md) | 14 real problems and their diagnoses |
| — | [Glossary](glossary.md) | The terms V2 introduced |

## Suggested reading order

```mermaid
flowchart LR
    V1[V1 guide] --> A[01 What changed]
    A --> B[02 Ingestion]
    B --> C[03 Retrieval]
    C --> D[04 Admin area]
    D --> E[05 Security]
    E --> F[06 Frontend]
    F --> G[07 Docker & tests]
    G --> H[08 Rebuild it]
    H --> I[09 Lessons]
```

- **Already read V1?** Start with 01, then 02 and 03: that's the heart of V2.
- **In a hurry?** Read 01, then 03 §3.7 (the worked example).
- **Want to build it?** Read everything once, then follow 08 stage by stage.

## The project's own V2 documents (read alongside)

| Document | What it is |
|---|---|
| [`docs/v2-architecture.md`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/docs/v2-architecture.md) | The V2 design, written before coding; §21 lists the build steps |
| [`docs/decisions.md`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/docs/decisions.md) | Decisions #30–#55 are V2's, each with its reason. **The best source of "why".** |
| [`docs/embeddings.md`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/docs/embeddings.md) | The embedding benchmark and the threshold calibration |
| [`docs/test-matrix.md`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/docs/test-matrix.md) | Every V2 scenario mapped to its tests |
| [`docs/v2-acceptance.md`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/docs/v2-acceptance.md) | Proof that V2 meets its goals, and known limitations |
| [`docs/sharing.md`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/docs/sharing.md) | Running, sharing and backing up the app (database **and** files) |
