# 02 · Documents and ingestion

**RAG** (Retrieval-Augmented Generation) means: before asking the model, *find* the few passages that are relevant to the question and put them in the prompt. The model then answers from that evidence instead of from memory. This chapter covers the first half, **ingestion**: how an uploaded file becomes searchable. [Chapter 03](03-retrieval-and-answers.md) covers the second half, answering.

```mermaid
flowchart LR
    subgraph Ingestion["Ingestion (once per document, in the background)"]
        U[Upload] --> X[Extract text] --> C[Clean] --> K[Chunk] --> E[Embed] --> S[(Postgres + pgvector)]
    end
    subgraph Answering["Answering (every message, chapter 03)"]
        Q[Question] --> R[Search nearest chunks] --> P[Prompt with evidence] --> M[LLM] --> V[Checked citations]
    end
    S --> R
```

---

## 2.1 Two kinds of documents

| | Company documents (knowledge base) | Customer files (attachments) |
|---|---|---|
| Who uploads | Admins (`/api/admin/documents`) | Any customer, into one of their chats |
| Who it answers | Every customer | Only that customer, only in that chat |
| Limits (defaults) | 25 MB, 500 pages, 500 documents, 1 GB in total | 10 MB, 50 pages, 5 per chat, 20 files and 50 MB per customer |
| Deleting | Admin deletes it; it stops being used immediately | Customer removes it, or deletes the chat: file, pages, chunks and cited excerpts are deleted permanently |

Both share one table (`documents`, with a `kind` column) and one pipeline. The limits come from `.env` (`KB_*`, `ATT_*`).

---

## 2.2 Uploading: never trust the file

```mermaid
sequenceDiagram
    participant B as Browser
    participant API as FastAPI
    participant FS as uploads volume
    participant DB as Postgres
    B->>API: POST multipart (streamed through nginx, unbuffered)
    API->>API: auth, rate limit, free disk space, quota pre-check (before reading the body)
    API->>FS: bytes → uploads/tmp (running size limit, sha256)
    API->>API: real type from the bytes; duplicate check by sha256
    API->>FS: move into uploads/{kind}/{id}
    API->>DB: insert document (queued), quotas re-checked under row locks
    API-->>B: 202 Accepted (the job runs in the background)
```

- **Streamed, counted, stopped early.** The body is parsed as it arrives and the upload stops the moment it passes the limit. Nothing reads 26 MB into memory first: [`upload.py:46` `receive_upload`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/documents/upload.py#L46).
- **The type comes from the content**, not the filename or the browser's claim: a PDF must start with `%PDF-`, and text must decode cleanly in an accepted encoding: [`validation.py:69` `sniff`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/documents/validation.py#L69).
- **The filename is cleaned and never used as a path**; stored files are named by ID: [`validation.py:32` `clean_filename`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/documents/validation.py#L32).
- **Move the file before committing the row.** If the row were committed first, a job could claim a document whose file isn't there yet (a review finding, decision #39): [`service.py:196` `create_document`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/documents/service.py#L196).
- **Quotas hold under races.** Two parallel uploads could each pass a "5 files per chat" check. The final check runs again under row locks, so only one wins (`test_per_customer_quota_holds_under_parallel_uploads`).
- **Duplicates** are detected by the file's sha256, within the same scope only: an admin's copy never blocks a customer's.

---

## 2.3 Extraction: in a sandbox

PDF parsers are large C libraries, and a malicious PDF could crash or hang them. So extraction runs in a **separate process** ([`extract_client.py:34` `extract_file`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/ingestion/extract_client.py#L34) starts it) that:
- starts with an **empty environment** (it can't read the API key or the database password),
- receives the file on **stdin** (it doesn't even know the path),
- **limits itself** before importing PyMuPDF: memory, CPU time, open files, no writing files, no new processes ([`extract.py:21` `_limit_self`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/documents/extract.py#L21)),
- has its output capped and a wall-clock timeout that **kills its whole process group**.

A crash there becomes a clear code (`corrupt_file`, `encrypted_pdf`, `extraction_timeout`…), never a crashed API: [`extract.py:46` `_extract_pdf`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/documents/extract.py#L46).

---

## 2.4 Cleaning and chunking

**Cleaning** ([`cleaning.py:63` `clean_pages`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/ingestion/cleaning.py#L63)) fixes what PDFs do to text: hyphenated line breaks, the same header or footer on every page, odd whitespace. It never empties a page (a test caught that bug). Pages with no text, such as scans, produce a warning; V2 has no OCR, and the UI says so.

**Chunking** ([`chunking.py:118` `chunk_pages`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/ingestion/chunking.py#L118)) cuts the text into pieces of about **350 tokens with 50 tokens of overlap**, never more than 480, preferring headings and paragraph breaks. Each chunk remembers its page range and heading.

```
[ chunk 1: ......................... ][overlap]
                               [overlap][ chunk 2: ........................ ][overlap]
```

Why chunk at all? The model can't read a whole manual for every question, and search works better on small, focused pieces. The overlap means a sentence cut at a boundary still appears whole in one of the two chunks.

---

## 2.5 Embeddings: meaning as numbers

An **embedding model** turns text into a list of numbers (a *vector*). Texts with similar meaning get vectors pointing in similar directions. Generic illustration (not project code):

```python
a = embed("How long do refunds take?")
b = embed("Refunds arrive within 5 business days.")
c = embed("Our office is closed on Sundays.")
cosine(a, b)  # ~0.80: related
cosine(a, c)  # ~0.30: unrelated
```

Choices made here (`docs/embeddings.md`, decision #43):
- **Model:** `BAAI/bge-small-en-v1.5`, 384 numbers per text. It runs on a laptop CPU, is **baked into the Docker image** and loads offline, so nothing is downloaded at runtime.
- **Measured, not guessed:** batch size 8 with 2 threads matched batch 32's speed at half the memory, which leaves CPU for chat.
- **Query prefix:** bge expects questions to start with a fixed instruction. We add it ourselves, so it's explicit and tested: [`fastembed_impl.py:52` `embed_query`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/embeddings/fastembed_impl.py#L52).
- **Tests use a fake embedder**, a hashed bag of words with the same 384 dimensions, so hundreds of tests run in seconds: [`fake.py:28` `FakeEmbedder`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/embeddings/fake.py#L28).

---

## 2.6 The job runner

Processing runs **inside the API process** (owner decision O11) as an asyncio loop: [`runner.py:84` `IngestionRunner`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/ingestion/runner.py#L84). The heavy parts don't block chat: extraction is a subprocess, and cleaning, chunking and embedding run in a thread.

```mermaid
stateDiagram-v2
    [*] --> queued: uploaded / re-index / retry
    queued --> processing: claimed (claim_token + 1)
    processing --> indexed: one transaction saves pages + chunks
    processing --> queued: transient error (retry with backoff)
    processing --> failed: permanent error, or too many attempts
    processing --> queued: shutdown (handed back) / startup recovery
    failed --> queued: admin re-index / customer Retry
```

The safety ideas, each one a real failure mode:
- **Claiming** with `FOR UPDATE SKIP LOCKED`: two loops can never take the same job, and customer files go first ([`runner.py:228` `_claim`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/ingestion/runner.py#L228)).
- **Fencing:** each claim bumps `claim_token`, and every later write checks it. If the document was deleted, re-queued or replaced meanwhile, the stale job can't write anything (`test_a_stale_claim_cannot_save`).
- **Recovery:** at startup, anything still `processing` belonged to a run that died; it is re-queued with backoff, or failed after the attempt limit ([`runner.py:170` `recover`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/ingestion/runner.py#L170)).
- **The save is one transaction** ([`runner.py:459` `_save`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/ingestion/runner.py#L459)): old chunks out, new chunks in, status `indexed`. A search sees the old version or the new one, never half. `indexed` is never shown for incomplete work (roadmap §14).
- **Storage hygiene** runs hourly: old temp files, files without a row, rows whose file vanished ([`runner.py:197` `purge_orphans`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/ingestion/runner.py#L197)).

---

## 2.7 Replace and re-index without downtime

- **Re-index** queues the document again. Its previous chunks keep answering until the new ones are saved, and if the re-index fails the old version stays in use (the admin sees "Re-index failed, previous version in use").
- **Replace** uploads a new file as a new document linked to the old one. When the new one is indexed, the same transaction deletes the old one: an atomic swap. A failed replacement leaves the old version.
- **Outdated:** each document stores the `index_config` it was built with (chunker version, sizes, embedding model). If the configuration changes, the admin sees "Outdated" and can re-index everything outdated in one click (roadmap §17: "re-index after changing chunking or embedding configuration").
- **Changing the embedding model** is a bigger operation with its own safe procedure: [chapter 04](04-admin-area.md#46-switching-the-embedding-model-safely).

---

## 2.8 Exercises

1. Upload the same file twice as admin. Which error do you get, and which detail tells the UI which document it duplicates?
2. Attach a scanned PDF. Follow the `no_extractable_text` code from the extractor to the message on the attachment chip.
3. Read `test_a_stale_claim_cannot_save` and explain in your own words what goes wrong without the `claim_token`.
4. Why does extraction get the file on stdin instead of a path? List what the child process could do with a path.

**Next:** [03 · Retrieval and answers →](03-retrieval-and-answers.md)
