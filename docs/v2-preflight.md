# V2 preflight checks (step 0)

Assumptions in `docs/v2-architecture.md` that had not been verified on this machine were checked **before** any V2 feature code was written. Everything ran in Docker on 2026-11-28 (Docker 29.9.3).

| # | Assumption | How it was checked | Result |
|---|---|---|---|
| 1 | The database image's pgvector supports HNSW iterative scan (needs ≥ 0.8.0) | `pg_available_extensions` in the `db` container | ✅ **vector 0.8.7** available (PostgreSQL 16.16) |
| 2 | PyMuPDF installs and works in `python:3.12-slim` | Throw-away container: build a PDF with text and a filled form field, an encrypted copy and a corrupt file | ✅ **PyMuPDF 2.2**. `get_text("text", sort=True)` returns the text in reading order. An encrypted PDF reports `needs_pass`. A corrupt file raises `FileDataError`. |
| 3 | fastembed loads `BAAI/bge-small-en-v1.5` offline, from a read-only folder | Downloaded into a volume, then loaded in a container with `--network none` and the volume mounted read-only, using `local_files_only=True` | ✅ **fastembed 0.9.1**, 384 dimensions. Load 0.2–0.3 s. 64 short chunks embedded in about 0.4 s (2 threads). The model files are **Qdrant's quantized ONNX export** (`Qdrant/bge-small-en-v1.5-onnx-Q`). |
| 4 | Groq follows evidence placed in a system message **before** the history, cites `[S#]` labels, and follows the "not found" rule | Two live requests to `qwen/qwen3.8-27b` (643 tokens in total) | ✅ The answerable question was answered from the evidence with `[S1]` on every fact. The unanswerable one started "I couldn't find this in our documents.", added a "Not from our documents:" line without business facts, and ended with the support contact. |

## Findings that change the implementation
1. **fastembed's `query_embed` does NOT add bge's query prefix** for this model. Its vector was identical to plain `embed` (cosine 1.0). The vector with the prefix differed (cosine 0.968). `embed_query` must add `"Represent this sentence for searching relevant passages: "` itself, as the architecture already specifies (§8.2). A unit test will pin this.
2. **PyMuPDF already includes filled form-field values in the page text** (the field value appeared in `get_text`). Adding `Field name: value` lines for every widget would duplicate them. The extractor adds a field line only when its value is **not already in the page text** (§7.2).
3. **The bge tokenizer can count beyond 512 tokens** when loaded from the model folder's `tokenizer.json` with truncation turned off (2,000 words gave 2,002 tokens). This makes it usable for chunk sizing (§7.2).
4. The model source (quantized ONNX from Qdrant) is recorded for supply-chain tracking (S15).

## V1 problems found while moving the test suites into Docker (fixed in step 0)
| Problem | Effect | Fix |
|---|---|---|
| `crypto.randomUUID()` only exists in secure contexts (HTTPS or `localhost`) | Over plain HTTP on any other host (a LAN demo per `docs/sharing.md`, or the Docker e2e network at `http://web`), sending the first message threw and the message was silently dropped. All 10 e2e tests failed in Docker. | `newUuid()` in `frontend/src/lib/utils.ts`: uses `crypto.randomUUID` when available, otherwise builds a v4 UUID from `crypto.getRandomValues` (available everywhere) |
| nginx `add_header` inheritance | `/` and `/assets/` set their own `Cache-Control`, so the server-level security headers never reached `index.html` | Headers moved to `security-headers.conf`, included in every location. Verified on `/`, `/c/<id>`, `/assets/`, `/health/live`. |
| A race in the e2e isolation test | It captured Alice's URL while the page could still be on `/` (the typing placeholder appears before the conversation exists), so Bob opened the new-chat page and the test failed | The test now waits for the `/c/<id>` URL and the finished reply before capturing |
