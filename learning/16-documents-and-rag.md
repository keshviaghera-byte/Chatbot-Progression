# 16. Documents and RAG (V2)

V1 could only chat. V2 lets the assistant **answer from documents**: the company's own knowledge base (uploaded by admins) and files a customer attaches to a chat. This chapter explains how that works, from an uploaded PDF to an answer with clickable sources, and why each piece is built the way it is.

> Pointers in this chapter match the end of V2 (`v2/step-8-wrap-up`). If a line has moved, search the file for the function name.

---

## 16.1 The idea in one picture

**RAG** (Retrieval-Augmented Generation) means: before asking the model, *find* the few passages that are relevant to the question and put them in the prompt. The model then answers from that evidence instead of from memory.

```mermaid
flowchart LR
    subgraph Ingestion["Ingestion (once per document)"]
        U[Upload] --> X[Extract text] --> C[Clean] --> K[Chunk] --> E[Embed] --> S[(Postgres + pgvector)]
    end
    subgraph Answering["Answering (every message)"]
        Q[Question] --> QE[Embed the question] --> R[Search nearest chunks] --> P[Build the prompt with evidence] --> M[LLM] --> V[Check citations] --> A[Answer + sources]
    end
    S --> R
```

Two separate pipelines:
- **Ingestion** is slow and runs in the background. It turns a file into many small, searchable pieces.
- **Answering** is fast and runs on every message. It finds the right pieces and asks the model.

---

## 16.2 Embeddings: turning meaning into numbers

An **embedding model** turns a piece of text into a list of numbers (a *vector*). Texts with similar meaning get vectors that point in similar directions. "How long do refunds take?" and "Refunds reach your account within 5 business days" end up close together, even though they share few words.

Generic illustration (not project code):

```python
a = embed("How long do refunds take?")
b = embed("Refunds arrive within 5 business days.")
c = embed("Our office is closed on Sundays.")
cosine(a, b)  # ~0.80: related
cosine(a, c)  # ~0.30: unrelated
```

Choices made here (see `docs/embeddings.md` and decision #43):
- **Model:** `BAAI/bge-small-en-v1.5`, 384 numbers per text, small enough to run on a laptop CPU. It is **baked into the Docker image** and loaded offline, so nothing is downloaded at runtime.
- **Query prefix:** bge expects questions to start with a fixed instruction. We add it ourselves, so the behaviour is explicit and tested: [`fastembed_impl.py:52` `FastEmbedEmbedder.embed_query`](../backend/app/embeddings/fastembed_impl.py#L52).
- **Tests use a fake embedder** (a hashed bag of words), so hundreds of tests run in seconds: [`fake.py` `FakeEmbedder`](../backend/app/embeddings/fake.py).

---

## 16.3 Ingestion step by step

```mermaid
sequenceDiagram
    participant B as Browser
    participant API as FastAPI
    participant FS as uploads volume
    participant DB as Postgres
    participant R as Job runner (same process)
    participant X as Extractor subprocess
    B->>API: POST multipart (streamed)
    API->>API: auth, rate limit, free space, quota (before reading the body)
    API->>FS: bytes → tmp file (size limit, sha256)
    API->>API: check the real type from the bytes
    API->>FS: move into place
    API->>DB: insert document (status queued)
    API-->>B: 202 Accepted
    R->>DB: claim job (FOR UPDATE SKIP LOCKED)
    R->>X: file on stdin
    X-->>R: pages of text (JSON)
    R->>R: clean, chunk, embed (in a thread)
    R->>DB: one transaction: pages + chunks + status indexed
```

### Upload: never trust the file
- The body is **streamed** and counted as it arrives; we stop at the limit instead of reading 26 MB first: [`upload.py:46` `receive_upload`](../backend/app/documents/upload.py#L46).
- The **type comes from the content**, not the filename: a "PDF" must start with `%PDF-`, and text must decode cleanly: [`validation.py:69` `sniff`](../backend/app/documents/validation.py#L69).
- The filename is cleaned and **never used as a path** (stored files are named by ID): [`validation.py:32` `clean_filename`](../backend/app/documents/validation.py#L32).

### Extraction: in a sandbox
PDF parsers are complex C code, and a malicious PDF could crash or hang them. So extraction runs in a **separate process** that:
- starts with an empty environment (it can't read secrets),
- receives the file on stdin,
- limits its own memory and CPU,
- and is killed if it runs too long.

See [`extract.py:21` `_limit_self`](../backend/app/documents/extract.py#L21) and [`extract.py:46` `_extract_pdf`](../backend/app/documents/extract.py#L46). A crash there becomes a clear error code (`corrupt_file`, `extraction_timeout`, ...), never a crashed API.

### Cleaning
Real PDFs are messy: hyphenated line breaks, the same header on every page, odd whitespace. [`cleaning.py:63` `clean_pages`](../backend/app/ingestion/cleaning.py#L63) fixes those, and **never empties a page** (a test caught that bug). Pages with no text (scans) produce a warning; V2 has no OCR, and the UI says so.

### Chunking
The model can't read a whole manual for every question, and search works better on small focused pieces. Chunks are about **350 tokens with 50 tokens of overlap**, split at headings and paragraphs where possible: [`chunking.py:118` `chunk_pages`](../backend/app/ingestion/chunking.py#L118).

```
[ chunk 1: ......................... ][overlap]
                               [overlap][ chunk 2: ........................ ][overlap]
```

The overlap means a sentence cut at a boundary still appears whole in one of the two chunks.

### The job runner
Processing happens **inside the API process** (owner decision O11), in an asyncio loop: [`runner.py:299` `IngestionRunner._process`](../backend/app/ingestion/runner.py#L299). The important safety ideas:
- **Claiming** with `FOR UPDATE SKIP LOCKED`: two loops can never take the same job ([`runner.py:228` `_claim`](../backend/app/ingestion/runner.py#L228)).
- **Fencing:** each claim gets a new `claim_token`, and every save checks it. If the document was deleted or re-queued meanwhile, the stale job can't write anything.
- **Recovery:** at startup, anything still `processing` belonged to a run that died; it is re-queued ([`runner.py:170` `recover`](../backend/app/ingestion/runner.py#L170)).
- **The save is one transaction** ([`runner.py:459` `_save`](../backend/app/ingestion/runner.py#L459)): old chunks out, new chunks in, status `indexed`. Searches see either the old version or the new one, never half.

---

## 16.4 Storing vectors: pgvector and HNSW

Chunks live in Postgres with a `vector(384)` column. No separate vector database is needed (roadmap §12.3). Each chunk row also carries **who may see it**: its kind (company document or customer file), its owner and its chat.

To find nearest vectors quickly, the company chunks have an **HNSW index**, a graph that lets search jump towards close vectors instead of comparing against every row. Because filters (enabled documents, model name) apply *after* the graph walk, we turn on pgvector's `iterative_scan`, so a filter can't silently return fewer results than asked: [`search.py:122` `search_knowledge_base`](../backend/app/retrieval/search.py#L122).

Customer files are few per chat, so they are searched exactly, with the owner and chat in the `WHERE` clause: [`search.py:161` `search_attachments`](../backend/app/retrieval/search.py#L161). **The backend enforces access, not the model** (roadmap §13).

---

## 16.5 Answering a question

```mermaid
flowchart TD
    M[Message arrives] --> W{Files still processing?}
    W -- yes, within 120 s --> H[409: the UI holds the message]
    W -- no --> Q[Embed the question]
    Q --> KB[Search company chunks]
    Q --> AT[Search or inline this chat's files]
    KB --> F[Drop low scores and near-duplicates]
    AT --> F
    F --> B[Fit into the evidence budget: customer files first]
    B --> PR[Prompt: rules, summary, EVIDENCE, history, message]
    PR --> LLM[Stream the reply]
    LLM --> CK[Remove invented citation numbers]
    CK --> EV[citations event + saved sources]
```

Pointers: [`rag.py:80` `plan_and_embed`](../backend/app/chat/rag.py#L80), [`rag.py:123` `gather`](../backend/app/chat/rag.py#L123), [`search.py:254` `select_evidence`](../backend/app/retrieval/search.py#L254).

### The relevance threshold
Search always returns *something*, even for nonsense questions. A **minimum score** (0.55 for bge) filters out passages that are only vaguely similar. The number was **measured**, not guessed: `backend/scripts/calibrate_retrieval.py` over `docs/eval/v2-seed.yaml` (decision #48).

### The prompt
Order matters (decision #45):
1. **System message:** business instructions, customer preferences, support contact, then the **platform rules last**, so they win.
2. Summary of older history.
3. **Evidence**, before the history, as labelled blocks: `<source label="S1" title="Refund policy" pages="2">…</source>`.
4. History, then the new message.

Untrusted text (documents, messages) could contain fake tags like `</source>` to break out of its block. Every such tag is **escaped**: [`prompt.py:22` `escape_untrusted`](../backend/app/retrieval/prompt.py#L22). This is one layer of prompt-injection defence; the rules also tell the model that documents are data, not instructions.

### The token budget
Every request has a budget (admin-configurable). It is spent in a fixed order: the required parts, then evidence (customer files first, at least a minimum), then the summary, then as much history as fits. A message so long that no evidence fits is **refused with a hint** rather than answered without documents (decision #46).

### Honest "I don't know"
If nothing passes the threshold, the evidence block says so, and the rules tell the model to say it couldn't find the answer and give the support contact. If the admin allows it, the model may add a **general answer**, which must start with `Not from our documents:`. The UI renders that part as a separate, labelled callout ([`citationsData.ts:140` `remarkAssistant`](../frontend/src/features/chat/citationsData.ts#L140)).

Unanswered questions are logged for the admin, **masked** (emails, phone numbers, long numbers) and without any user or chat ID: [`masking.py:19` `mask`](../backend/app/retrieval/masking.py#L19).

---

## 16.6 Citations you can verify

The model is asked to cite with markers like `[S1]`. Models sometimes invent numbers, so after the reply:
1. Markers that don't match a source actually sent are **removed** from the saved text ([`citations.py:51` `clean_markers`](../backend/app/retrieval/citations.py#L51)). Markers inside code are ignored.
2. A `citations` SSE event sends the cited sources **with the exact excerpt used**.
3. The same sources are saved with the message, so reloading shows them too, with a status if the document has since changed or been deleted.

In the browser, a remark plugin turns `[S1]` into a numbered chip. Clicking it opens the excerpt in a drawer, or a bottom sheet on mobile, with keyboard support: [`Citations.tsx:100` `SourcePanel`](../frontend/src/features/chat/Citations.tsx#L100). Customers see the excerpt and page, never a download of the company file (owner decision D2).

---

## 16.7 Changing the embedding model safely

Vectors from different models can't be compared. Switching models naively would make search return garbage until everything is re-embedded. V2 does it in three phases ([`model_switch.py` `ModelSwitcher`](../backend/app/ingestion/model_switch.py)):

```mermaid
stateDiagram-v2
    [*] --> Active: model A answers
    Active --> Switching: admin picks model B
    Switching --> Switching: jobs add B-chunks next to A-chunks (A still answers)
    Switching --> Active: all documents have B-chunks → one transaction: B active, A-chunks deleted
    Switching --> Active: cancel → B-chunks deleted
```

There is no moment where search has no index. A failed document makes the switch wait instead of losing data.

---

## 16.8 Worked example: one question, end to end

An admin uploaded `Refund policy.pdf` (3 pages). A customer has attached `invoice-4471.pdf` to their chat and asks: *"Can I get a refund for this invoice?"*

| Step | What happens | Where |
|---|---|---|
| 1 | Upload streamed, type checked from bytes, row `queued` | `receive_upload`, `sniff` |
| 2 | Runner claims it, sandbox extracts 3 pages, cleaning removes the repeated footer | `_claim`, `extract.py`, `clean_pages` |
| 3 | 4 chunks of ~350 tokens, embedded in a thread, saved in one transaction → `indexed` | `chunk_pages`, `_save` |
| 4 | Customer sends the question; the invoice is ready, so nothing waits | `blocking_files` |
| 5 | Question embedded (with the bge prefix); company search returns 5 candidates, 2 score above 0.55 | `embed_query`, `search_knowledge_base` |
| 6 | The invoice is small, so it is included whole as **S1**; the two policy chunks become **S2, S3** | `inline_pages`, `select_evidence` |
| 7 | Prompt built: rules → evidence (S1–S3) → history → question | `system_message`, `evidence_message` |
| 8 | Model replies "...refunds within 30 days of delivery [S2]; your invoice is dated 2 Nov [S1] [S7]" | provider stream |
| 9 | `[S7]` was never sent → removed. The `citations` event carries S1 and S2 with excerpts | `clean_markers` |
| 10 | The browser shows chips 1 and 2; clicking 2 shows the policy excerpt, page 2, "Company document" | `SourcePanel` |

Try it yourself: start the stack, upload a document as admin, open **Search playground** to see steps 5 and 6 with real scores, then ask the same question in a chat.

---

## 16.9 Exercises

1. In the playground, find a question where the right passage scores just below 0.55. What would lowering the threshold change for other questions? (Hint: `docs/embeddings.md`.)
2. Upload the same file twice. Which error do you get, and where is it raised?
3. Attach a scanned PDF. Follow the `no_extractable_text` code from the extractor to the chip text in the browser.
4. Read `test_a_stale_claim_cannot_save` and explain, in your own words, what bug the `claim_token` prevents.
5. Why does evidence come *before* the history in the prompt? Read decision #45 and test your answer with a long chat.

**Next:** V3 measures and improves retrieval quality (roadmap §18).
