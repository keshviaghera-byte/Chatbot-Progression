# Answer quality with an LLM judge (V3 step 8)

Result: `results/20261130-060044-answers-v3-final.json`, merged from 5 batches of 5 cases (`v3-b1` … `v3-b5`).
Configuration: the defaults after steps 4–7 (hybrid search, jina reranker on the top 10, evidence budget
1,200, `retrieval_min_score` 0.55), with `qwen/qwen3.8-27b` as both the answer model and the judge. Rubric:
`kartivo/judge-rubric.md`. Subset: the 25 cases in `kartivo/judge-subset.yaml`.

```bash
./scripts/dev.sh answers --only id,id,... --label NAME      # one batch (~5 min for 5 cases)
./scripts/dev.sh answers --merge FILE,FILE,... --label NAME # combine batches, no LLM calls
```

**Why batches:** the first full run was stopped on 2026-11-29 when the machine ran low on memory. Each
batch is a fresh container, so memory is released between batches (free RAM stayed ~5 GB). The merge
refuses batches made with a different dataset, knowledge base or config.

## Results

| Metric | Value | Meaning |
|---|---|---|
| Faithfulness | **0.976** | Share of the answer's claims supported by the evidence it was given |
| Relevancy | 0.920 | Answers the actual question |
| Correctness | **0.834** | Share of the expected facts stated correctly (answerable cases) |
| Abstention | **1.000** | Unanswerable or adversarial cases (3) declined instead of inventing |
| Has citation | 0.864 | Answerable cases with at least one `[S#]` citation |
| Citation correct | 0.947 | Cited at least one expected source, when it cited |
| Judge parse failures | 0 | |
| Tokens | 84,566 | ~3.4k per case (answer + judge) |
| Answer latency (avg) | 1.40 s | |

**Reading it:** the model almost never invents (faithfulness 0.98, abstention 1.0). The losses are
answers that are **missing** or **wrong in reasoning**, not made up.

## The weak cases, traced

| Case | What happened | Layer at fault |
|---|---|---|
| `returns-phone-change-of-mind` | The Returns policy chunk with "not returnable because you changed your mind" **was sent** (S2), yet the model replied "I couldn't find this" | **Generation**: the model missed a rule phrased differently from the question |
| `cat-ph-2210-price` | Search ranked the right catalogue chunk 2nd, but it was **not sent**: its cosine score is below the 0.55 threshold. Hybrid search found it by keyword (the SKU); the threshold is still applied to the vector score only | **Selection**: the threshold and hybrid search disagree on exact lookups |
| `fa-slim-fit-sizing` | Evidence "slim fit runs one size smaller" was sent; the model sized **down** (M) instead of up (XL) | **Generation**: reasoning error |
| `multi-cracked-screen-cover` | Correct on warranty and ADLD price; left out the phone's price and the ₹999 deductible | **Generation / budget**: partial multi-document answer |
| `follow-topic-switch-trade-in` | Right answer, one of four expected details missing | Minor |

A second pattern: the answer sometimes ends with a bare line **"our support team"**. The evaluation
database has no support contact configured, so the prompt falls back to the words "our support team"
(`app/retrieval/prompt.py`), and the model prints them like a contact. In production this shows only
if the admin leaves **Support contact** empty in Admin → Settings.

## Fixed along the way

Running all 25 cases exposed two answer-key bugs in `kartivo/dataset.yaml` that retrieval metrics
never touched (they don't read `expected_facts`):

1. A bare `no` / `yes` in a YAML list is read as a boolean, which crashed the judge prompt (24 cases).
2. **Amounts with commas were split**: `[₹200 to ₹50,000]` became `"₹200 to ₹50"` and `0`, so the
   judge graded against broken facts (15 cases).

Every `expected_facts` item is now quoted, and `dataset.validate` rejects any non-text value
(`test_validate_rejects_yaml_booleans_in_facts`). Results from before the fix were discarded.

## Not changed here (recommendations)

- **Threshold on exact lookups:** let a chunk that matched the keyword query pass the threshold, or
  apply it to the reranker score. Measure with `dev.sh eval` before adopting.
- **"Couldn't find" when the rule is there:** a prompt test (e.g. telling the model to check each source
  for rules that apply to the product category) on the generation failures above.
- **Set a support contact** in Admin → Settings on every deployment.

## Limits of these numbers

- 25 cases; one case moves a metric by 0.04–0.05. Treat differences under ~0.05 as noise.
- The judge is the same model as the one answering, so it may share its blind spots. Owners should
  check a sample by hand (`kartivo/review-checklist.md`, section B).
- One run; the model is not fully deterministic even at temperature 0.
