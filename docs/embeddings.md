# Embedding model: benchmark and choice (roadmap §12.2)

Measured on 2026-11-28 in Docker on this machine (Intel i5-13500H, 16 logical CPUs, 16 GB RAM) with `backend/scripts/benchmark_embeddings.py`:

```sh
MSYS_NO_PATHCONV=1 docker compose --profile test run --rm -e EMBEDDING_BATCH=8 -e EMBEDDING_THREADS=2 tests python -m scripts.benchmark_embeddings
```

## Model
| | |
|---|---|
| Model | `BAAI/bge-small-en-v1.5` (MIT), 384 dimensions, max 512 tokens |
| Files | Qdrant's quantized ONNX export, `Qdrant/bge-small-en-v1.5-onnx-Q` (via fastembed 0.9.1, Apache-2.0) |
| Query instruction | `Represent this sentence for searching relevant passages: `, added by our code (fastembed doesn't add it, see `docs/v2-preflight.md`) |
| Why not `all-MiniLM-L6-v2` | Its 256-token input limit would cut our ~350-token chunks |

## Results (256 chunks of 320 tokens, then 50 single queries)
| Batch | ONNX threads | Chunks/s | Peak memory (RSS) | Query median | Query P95 |
|---|---|---|---|---|---|
| **8** | **2** | **6.7** | **406 MB** | **10.9 ms** | **20.6 ms** |
| 8 | 4 | 9.7 | 406 MB | 8.6 ms | 12.1 ms |
| 32 | 2 | 6.3 | 876 MB | 11.5 ms | 22.0 ms |
| 32 | 4 | 9.5 | 873 MB | 8.7 ms | 10.9 ms |

- Model load: about 0.3 s. Memory: about 112 MB before loading, about 300 MB after.
- **Batch 8 is as fast as batch 32 but has less than half the memory peak**, so the pipeline uses batch 8.
- **2 threads** (`EMBEDDING_THREADS=2`) keep CPU free for chat, which runs in the same process (O11). A 50-page document (about 150 chunks) embeds in about 22 s; 4 threads would cut that to about 15 s.
- **Query embedding** adds about 11 ms to a chat turn.

## Image size
| Image | Size |
|---|---|
| `ai-assistant-api` (runtime) after V2 step 4 | 1.01 GB |
| of which: Python dependencies layer (includes onnxruntime, numpy, PyMuPDF) | 468 MB |
| of which: the model files (`/models`) | 67 MB |
| V1 runtime image (for comparison, `learning/v1/13`) | about 375 MB |

## Memory limit for the `api` container
Process with the model loaded (~300 MB) + embedding peak (~100 MB) + extractor subprocess cap (`EXTRACT_MEMORY_MB`, 1 GB) + headroom → **`mem_limit: 2g`** in `docker-compose.yml`. A model switch (§8.4) temporarily holds two models (+~200 MB), which still fits.

## Retrieval quality
Measured on the seed evaluation set in step 5 (`docs/eval/v2-seed.yaml`), where `retrieval_min_score` is calibrated.

## Retrieval threshold calibration (step 5)
`backend/scripts/calibrate_retrieval.py` on `docs/eval/v2-seed.yaml` (14 knowledge-base questions over the four Acme documents, real bge model, same cleaning and chunking as the pipeline):

| Measure | Result |
|---|---|
| Expected document ranked first (answerable questions) | **11 / 11 (100%)** |
| Lowest best score of an answerable question | 0.571 ("duplicate invoice") |
| Highest best score of an unanswerable question | 0.576 ("ship to Iceland", which is close to the shipping FAQ) |
| Error-minimising threshold | 0.58 (1 miss: drops "duplicate invoice") |
| **Chosen default `retrieval_min_score`** | **0.55** |

**Why 0.55 rather than 0.58:** dropping a relevant passage produces a wrong "not found". Letting a borderline passage through is caught by the platform rules: the model only answers from what the passage says, and says "not found" otherwise. Admins can tune it at runtime in the settings, and the search playground shows the scores. The seed set is small (four short documents, one chunk each), so V3 re-measures on a larger set.
