# V5 architecture: memory

How long-term memory works. Plan: `docs/v5-plan.md`. Decisions #83–#90 in `docs/decisions.md`.
Security: `docs/v5-security.md`. Measurement: `docs/eval/memory.md`.

## The idea in one paragraph

Conversation history is what happened in one chat. **Memory** is a few short facts about a customer that
are useful in *later* chats: "Prefers replies in Hindi.", "Lives in Pune.", "Waiting for a refund on
order KRT-104213.". The model may **propose** memories; code decides:
- what is allowed (an allowlist plus a sensitive filter, using only the customer's own words);
- whose memory it is (the session user);
- when it is used (relevance and a budget);
- how it is corrected and deleted.

Customers opt in, see every change ("Memory updated · Undo"), and manage everything on their Memory
page.

## Flow

```
customer message ─► reply as usual ─┬─ "remember…/forget…"? ─► extraction at once ─► memory_updated ─► done
                                    └─ every 3rd customer message ─► extraction in the background
extraction: customer's messages since the cursor + their memories (m1, m2…) ─► JSON proposals
          ─► code: allowlist, sensitive text and quote, quote in the customer's words, refs, duplicates, limits
          ─► memories (supersede by key) ─► memory_extractions (numbers only)

next message ─► embed (reuses the RAG vector) ─► the customer's active memories:
               always-on preferences + others with cosine ≥ 0.42, top 5
          ─► <customer_memory> block (≤ 300 tokens, before the evidence, dropped first when tight)
          ─► message_memories (shown as "Used N memories")
```

## Pieces

| Part | Where | Role |
|---|---|---|
| Rules | `app/memory/rules.py` | Kinds and keys allowlist, `ALWAYS_ON_KEYS`, sensitive filter, quote masking (own KRT-/TKT- numbers kept) |
| Service | `app/memory/service.py` | Add (supersede by key, duplicates, limit), edit, delete with older versions, delete all, undo, forget, lazy purge, provenance, export, embeddings per model, per-user retrieval |
| Extraction | `app/memory/extract.py` | Explicit-request detection, the prompt (claims stay claims), one JSON-mode request, code checks, usage kind `memory`, run statistics |
| Chat | `app/chat/service.py` | `_memory_on`, `_recall`, the memory block in `_build_request`, `_record_memories`, `_extract_trigger`, explicit extraction before `done`, background extraction after the reply is saved |
| Provider | `app/providers/*` | `ChatRequest.json_mode` (Groq `response_format`), `ProviderJsonInvalid` (`json_validate_failed`); fake markers `[fake:memory {...}]`, bad JSON, JSON failure |
| Customer API | `app/api/memory.py` | List, consent, add, edit, delete, delete all, undo, export |
| Admin API | `app/api/admin/memory.py` | Numbers only; account count and audited delete-all |
| UI | `features/memory/*`, `ChatPage`, `Thread`, `AdminMemoryPage` | Opt-in banner, notes under replies, temporary chats, the Memory page, Admin → Memory |
| Evaluation | `app/evaluation/memory.py`, `docs/eval/memory/` | Kind `memory` |

## Data

| Table / column | What |
|---|---|
| `memories` | Owner, kind (`preference`, `profile`, `context`), optional key (**one active per key and user**), text ≤ 200, status (`active`, `superseded`), `previous_id`, source (`explicit`, `extracted`, `manual`, `edited`), source chat and message, masked quote, embedding with its model name, `expires_at` (context), `superseded_at`, use count, last used |
| `message_memories` | Which memories a reply was given |
| `memory_extractions` | One row per run: trigger, status, proposed, stored, drop reasons, tokens. Never text |
| `users.memory_enabled`, `memory_decided_at` | The customer's choice (`NULL` = not asked yet) |
| `conversations.temporary`, `memory_through_seq` | No memory in this chat; the extraction cursor |
| `llm_calls.kind = 'memory'` | Extraction usage (counts toward the daily limit) |

## Settings (Admin → Memory)

| Setting | Default |
|---|---|
| `memory_enabled` | off (seed `MEMORY_ENABLED`) |
| `memory_auto_extract` | on |
| `memory_extract_every` | 3 customer messages |
| `memory_top_k` | 5 |
| `memory_min_score` | **0.42** (calibrated, decision #90) |
| `memory_budget_tokens` | 300 |
| `memory_context_days` | 90 |
| `memory_max_per_user` | 200 |

## Cost

- **One extraction:** about 530 tokens on qwen (measured). Automatic extraction runs every 3 customer
  messages and on explicit requests, so it costs about 180 tokens per customer message on average.
- **The memory block:** only when there are memories to show, at most 300 tokens.
- **Retrieval:** no LLM call (embeddings, which RAG already computes).
