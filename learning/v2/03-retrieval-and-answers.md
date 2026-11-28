# 03 · Retrieval and answers

[Chapter 02](02-documents-and-ingestion.md) turned files into chunks with vectors. This chapter follows one customer message from arrival to an answer with clickable sources, and explains how the app stays honest when the documents don't contain the answer.

---

## 3.1 Storing and searching vectors

Chunks live in Postgres with a `vector(384)` column (the **pgvector** extension). There's no separate vector database (roadmap §12.3): the text, its metadata, its access rules and its vector sit in one row and one transaction.

**Company documents** are searched through an **HNSW index**: a graph that lets search jump towards nearby vectors instead of comparing against every row (migration `c5f8a2d4e6b1`, line 152). One subtlety: the graph walk finds the nearest vectors *first*, and filters (enabled documents, current model) apply *afterwards*, so a filter could silently return fewer results than asked. pgvector 0.8's `iterative_scan` keeps walking until enough rows pass: [`search.py:122` `search_knowledge_base`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/retrieval/search.py#L122).

**Customer files** are few per chat, so they're searched exactly, with the owner and the chat in the `WHERE` clause: [`search.py:161` `search_attachments`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/retrieval/search.py#L161). A small file is included **whole** instead of searched: [`search.py:213` `inline_pages`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/retrieval/search.py#L213).

> **The backend enforces access, not the model** (roadmap §13). A chunk from another customer is never retrieved "because it was similar". It never reaches the prompt at all.

---

## 3.2 One message, step by step

```mermaid
flowchart TD
    M[Message arrives] --> W{A file in this chat<br/>still processing?}
    W -- "yes, within 120 s" --> H["409 attachments_processing<br/>(the UI holds the message)"]
    W -- "no, or the wait is over" --> Q[Embed the question]
    Q --> KB[Search company chunks]
    Q --> AT[Search or inline this chat's files]
    KB --> F[Drop low scores and near-duplicates]
    AT --> F
    F --> B["Fit into the evidence budget<br/>(customer files first)"]
    B --> PR["Prompt: rules → summary → EVIDENCE → history → message"]
    PR --> LLM[Stream the reply]
    LLM --> CK[Remove invented citation numbers]
    CK --> EV["citations event + saved sources<br/>(or a knowledge gap)"]
```

Pointers: [`rag.py:80` `plan_and_embed`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/chat/rag.py#L80), [`rag.py:123` `gather`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/chat/rag.py#L123), [`search.py:254` `select_evidence`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/retrieval/search.py#L254), and the whole preparation in [`service.py:133` `prepare_new_turn`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/chat/service.py#L133).

Details worth knowing:
- **Waiting for files** ([`search.py:113` `blocking_files`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/retrieval/search.py#L113)): a never-indexed file blocks sending for up to `ATTACHMENT_WAIT_MAX_S`. After that, the message goes through with a note ("the file is still being processed"), so a stuck job never locks a chat.
- **The search query** isn't always just the last message: a short follow-up ("and for lamps?") is combined with the previous question, so it still finds the right passages.
- **Embedder down?** The answer fails with `retrieval_unavailable` (retryable) instead of silently answering without documents.
- **Retry runs retrieval again.** A regenerated reply gets fresh sources, not the old ones.

---

## 3.3 The relevance threshold

Search always returns *something*, even for nonsense questions. A **minimum score** filters out passages that are only vaguely similar. The value 0.55 was **measured**, not guessed: `backend/scripts/calibrate_retrieval.py` over the 16 cases in `docs/eval/v2-seed.yaml`. 0.58 would already drop a relevant passage (decision #48). Admins can tune it under Settings, and the **search playground** shows each passage's score and whether it would be used.

---

## 3.4 The prompt and the budget

The prompt order changed from V1 (decision #45):

```mermaid
flowchart TB
    S1["1 · System message<br/>business instructions → customer preferences (tone, format only)<br/>→ support contact → <b>platform rules, last, so they win</b>"]
    S2["2 · Summary of older history (if any)"]
    S3["3 · Evidence: one block per source<br/>&lt;source label=&quot;S1&quot; title=&quot;Refund policy&quot; pages=&quot;2&quot;&gt;…&lt;/source&gt;<br/>or a note: nothing relevant found / no documents"]
    S4["4 · History (old [S#] markers removed)"]
    S5["5 · The new message"]
    S1 --> S2 --> S3 --> S4 --> S5
```

Pointers: [`prompt.py:72` `system_message`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/retrieval/prompt.py#L72), [`prompt.py:37` `platform_rules`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/retrieval/prompt.py#L37), [`prompt.py:118` `evidence_message`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/retrieval/prompt.py#L118).

**Why evidence before history?** The model pays most attention to the start and the end. The question is at the end; putting the evidence right after the rules keeps it prominent and stable while the history grows.

**Old citation markers are removed from history.** Otherwise the model would see "[S2]" in an old reply and cite a label that now means something else.

**The budget** is admin-configurable (Admin → Settings) and spent in a fixed order (decision #46):

```mermaid
flowchart LR
    R["required:<br/>system message + new message"] --> E["evidence<br/>(customer files' share first,<br/>whole sources only)"] --> SU[summary] --> HI[history, newest first]
```

If the message is so long that not even the minimum evidence fits, it is **refused with a hint** rather than answered without documents. The admin settings page shows this as a live bar and blocks settings that can't work ([chapter 04](04-admin-area.md)). The V1 trimming logic still does the history part: [`context.py:43` `compute_budget`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/conversations/context.py#L43).

---

## 3.5 Honest "I don't know"

When nothing passes the threshold, the evidence block says so, and the platform rules require the model to say it couldn't find the answer and to give the **support contact**. If the admin allows it (owner decision D1), the model may add a **general answer**, which must start with `Not from our documents:`. The UI renders that part as a separate, labelled callout ([chapter 06](06-frontend-in-v2.md)). In **strict mode** there's no general answer at all.

Unanswered questions go to the **knowledge-gap log**, so the admin can add the missing document ([`service.py:860` `_log_gap`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/chat/service.py#L860)):
- only when no company passage passed, no customer file was used, nothing was cited and the question has at least 4 words,
- **masked** (emails, phone numbers, card-like and long numbers, URLs) by [`masking.py:19` `mask`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/retrieval/masking.py#L19),
- grouped by a hash of the masked text, with **no user or chat stored** (owner decision D3).

---

## 3.6 Citations you can verify

The model cites with markers like `[S1]`. Models sometimes invent numbers, so after the reply ([`service.py:891` `_check_citations`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/chat/service.py#L891)):
1. Markers that don't match a source actually sent are **removed** from the saved text ([`citations.py:51` `clean_markers`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/backend/app/retrieval/citations.py#L51)). Markers inside code are ignored.
2. A `citations` SSE event (after the text, before `done`) sends only the **cited** sources, each with the exact excerpt that was used.
3. The same sources are saved with the message (`message_sources`), so reloading shows them too. Each carries a status: `available`, `document_updated`, `document_removed` or `file_deleted`.

The SSE stream from V1 gains one event: `user_message` → `assistant_started` → `delta`* → **`citations`** → `usage` → `done`.

---

## 3.7 Worked example

An admin uploaded `Refund policy.pdf` (3 pages). A customer has attached `invoice-4471.pdf` to their chat and asks: *"Can I get a refund for this invoice?"*

| Step | What happens | Where |
|---|---|---|
| 1 | Upload streamed, type checked from bytes, row `queued` | `receive_upload`, `sniff` |
| 2 | Runner claims it, the sandbox extracts 3 pages, cleaning removes the repeated footer | `_claim`, `extract.py`, `clean_pages` |
| 3 | 4 chunks of ~350 tokens, embedded in a thread, saved in one transaction → `indexed` | `chunk_pages`, `_save` |
| 4 | Customer sends the question; the invoice is ready, so nothing waits | `blocking_files` |
| 5 | Question embedded (with the bge prefix); company search returns 5 candidates, 2 score above 0.55 | `embed_query`, `search_knowledge_base` |
| 6 | The invoice is small, so it's included whole as **S1**; the two policy chunks become **S2**, **S3** | `inline_pages`, `select_evidence` |
| 7 | Prompt built: rules → evidence (S1–S3) → history → question | `system_message`, `evidence_message` |
| 8 | Model replies "…refunds within 30 days of delivery [S2]; your invoice is dated 2 Nov [S1] [S7]" | provider stream |
| 9 | `[S7]` was never sent → removed. The `citations` event carries S1 and S2 with excerpts | `clean_markers` |
| 10 | The browser shows chips 1 and 2; clicking 2 opens the policy excerpt, page 2, "Company document" | `SourcePanel` ([06](06-frontend-in-v2.md)) |

Try it: start the stack, upload a document as admin, open **Search playground** to see steps 5–6 with real scores, then ask the same question in a chat.

---

## 3.8 Exercises

1. In the playground, find a question whose right passage scores just below 0.55. What would lowering the threshold change for *other* questions? (`docs/embeddings.md`)
2. Ask a question with `[fake:bad_cite]` on the fake provider (`PROVIDER=fake`). Where does `[S9]` disappear, and what does the stored message contain?
3. Why are old `[S#]` markers removed from history? Construct a two-turn conversation where keeping them would mislead the model.
4. Turn on strict mode in Settings and ask something the documents don't cover. Compare the reply with general answers allowed.

**Next:** [04 · The admin area →](04-admin-area.md)
