# V2 glossary

Terms introduced in V2. V1's terms are in [`../v1/glossary.md`](../v1/glossary.md).

| Term | Meaning | Chapter |
|---|---|---|
| **Admin / customer** | The two roles in V2: admins run the business side, customers chat. Stored in `memberships` | 04 |
| **Attachment** | A file a customer adds to one chat; used only there, deleted with the chat | 02, 06 |
| **Audit event** | A row recording who changed what, with before/after values, written in the same transaction as the change | 04 |
| **Chunk** | A small piece of a document (~350 tokens) that is embedded and searched on its own | 02 |
| **Citation marker** | `[S1]` in a reply: points to a source block that was actually sent; invented numbers are removed | 03 |
| **Claim token / fencing** | A counter bumped on every job claim; saves check it, so a stale job can't overwrite newer work | 02 |
| **Content sniffing** | Deciding a file's type from its bytes (e.g. `%PDF-`), not from its name | 02, 05 |
| **Content-Security-Policy (CSP)** | A response header telling the browser which scripts, styles, images and connections a page may use | 05 |
| **Cosine similarity** | How closely two vectors point the same way (1 = same meaning, ~0 = unrelated) | 02 |
| **Embedding** | A list of numbers representing a text's meaning; similar texts get nearby vectors | 02 |
| **Evidence** | The source blocks put into the prompt for one answer | 03 |
| **Focus trap** | Keeping keyboard focus inside an open dialog until it closes | 06 |
| **General answer** | Optional part of a reply starting "Not from our documents:", shown as a labelled callout | 03, 06 |
| **HNSW** | A graph index for fast approximate nearest-neighbour search over vectors (pgvector) | 03 |
| **Ingestion** | Upload → extract → clean → chunk → embed → store; runs in the background | 02 |
| **Knowledge base** | The company documents admins upload; used to answer every customer | 02 |
| **Knowledge gap** | An unanswered question, masked and anonymous, listed for the admin | 03, 04 |
| **Model switch** | Moving to another embedding model by adding its chunks first and promoting it in one transaction | 04 |
| **Multi-stage build** | A Dockerfile with several `FROM` stages; later stages copy only what they need from earlier ones | 07 |
| **Optimistic concurrency** | Saving only if the `version` you read is still current; otherwise a conflict instead of a silent overwrite | 04 |
| **pgvector** | Postgres extension that adds a vector column type and similarity search | 03 |
| **Prompt injection** | Text in a document or message that tries to give the model instructions; we escape our tags and treat documents as data | 05 |
| **RAG** | Retrieval-Augmented Generation: find relevant passages first, then let the model answer from them | 02 |
| **Relevance threshold** | Minimum similarity score for a passage to be used (0.55 for bge, measured) | 03 |
| **Remark plugin** | A function that rewrites the markdown syntax tree before it is rendered (used for citation chips) | 06 |
| **Runtime settings** | Behaviour admins change live (budget, models, instructions), stored in one database row | 04 |
| **Sandbox (extraction)** | The limited subprocess that parses files: no environment, file on stdin, resource limits, timeout | 02, 05 |
| **Secure context** | HTTPS or localhost; some browser APIs (e.g. `crypto.randomUUID`) exist only there | 09 |
| **SKIP LOCKED** | `SELECT … FOR UPDATE SKIP LOCKED`: take the next free row, skipping rows another transaction holds | 02 |
| **tmpfs** | A filesystem in memory; the e2e database uses it so every run starts empty | 07 |

**Back to:** [the V2 guide](README.md) · [the overview of both guides](../README.md)
