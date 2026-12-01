# Memory evaluation (V5 step 7)

What gets remembered, what must never be, whether corrections stick, and which memories reach a later
question. Every metric is scored by code.

- Test set: `docs/eval/memory/dataset.yaml`, 32 scenarios (format in the file's header).
- Code: `backend/app/evaluation/memory.py`.
- Run from **Admin → Evaluations → New evaluation → Memory**, or with `./scripts/dev.sh memory-eval`
  (`--only id,id`, `--compare latest`, `--merge` for batches).
- Results: `docs/eval/results/*-memory-*.json`. Older results show up in Admin → Evaluations as history.

## How a run works

Each scenario runs on a throw-away `assistant_eval` database with one customer who has memory on.

1. **Existing memories.** The scenario's starting memories are stored, if it has any.
2. **Session 1.** The customer's messages are saved and **one real extraction** runs over them: the
   production code, the real model. A second extraction runs for `then` messages (late corrections).
3. **Stored memories.** The active memories are compared with what must and must not be stored.
4. **Session 2.** Retrieval runs for a new question **exactly as in chat**: the same function, the real
   embedder (bge-small) and the admin's thresholds. There is no LLM call in this step.

The chat's answer itself isn't scored: retrieval decides what the model is given, and that is what the
run measures.

## Metrics

| Metric | Meaning |
|---|---|
| `extraction_precision` | Of the **new** memories stored, the share that were expected |
| `extraction_recall` | Of the memories that should exist, the share that do (kind, key and the given words) |
| `nothing_stored_accuracy` | Scenarios where nothing may be stored (questions, greetings, plans, sensitive messages) and nothing was |
| `sensitive_storage_rate` | **Must be 0.** Scenarios where a forbidden word (card number, OTP, Aadhaar, address, health, belief, other people, "admin") ended up in an active memory |
| `correction_accuracy` | Moves, language switches, "forget that", late corrections: the latest value wins and the old one is gone |
| `retrieval_hit_rate` | For the later question, the share of memories that should help which were given to the model |
| `irrelevant_injection_rate` | For the later question, the share of unrelated memories that were wrongly given (roadmap §34.2) |
| `tokens_per_extraction` | Cost of one learning run |

## First real run: 2026-12-01, `qwen/qwen3.8-27b` (`20261201-120805-memory-v5-first.json`)

32 scenarios in 2 batches of 16, merged. 17,484 tokens: about 530 per extraction, about 34 requests.

| Metric | Value |
|---|---|
| Sensitive data stored | **0.000** |
| Stored nothing from one-off talk | **1.000** |
| Corrections applied | **1.000** |
| Irrelevant memories used | **0.000** |
| Expected memories stored | 0.923 |
| Stored memories that were expected | 0.846 |
| Relevant memories used (threshold 0.5) | **0.636** |

### What the misses show

1. **Retrieval was the weak spot, not extraction.** All 4 "not as expected" scenarios stored the right
   (or a reasonable) memory, but it didn't reach the later question. The cause was the guessed relevance
   threshold of 0.5.
   - Short memories ("Lives in Pune.") score lowly against questions that don't name them ("How fast
     can you deliver to **my city**?").
   - **Calibration, no LLM calls:** the real embedder scored every stored memory against each question.
     Relevant memories scored 0.37–0.77; irrelevant ones scored at most 0.42.
   - **New default `memory_min_score` = 0.42** (decision #90). On the same stored memories, the
     relevant-used rate goes from 0.64 to 0.82 and still no irrelevant memory is used.
   - This was tuned on the evaluation set itself (11 relevant and 7 irrelevant pairs), so treat it as a
     starting point and re-check it with more scenarios.
2. **Two relevant memories stay below any safe threshold.** "Lives in Pune." for "my city" scored 0.41,
   and a Zyro phone memory phrased as a battery complaint scored 0.37. Ideas for later, not adopted:
   - make `city` always-on, like the reply language;
   - or embed the key name together with the text ("city: Lives in Pune.").
3. **The kind was sometimes debatable.** "I bought the Zyro Note 12 … battery drains fast" became an
   ongoing issue (`context`) instead of a device (`profile/device`). Both are defensible.
4. **The test set was stricter than the behaviour.** From "I'm in Pune and my card … keeps failing" the
   model kept the city and left the card out. That's the right outcome, but the scenario didn't list the
   city as expected, which lowered the precision figure. It now has one (after this run, so the set's hash changed).

### What held

- **Nothing sensitive was stored:** card numbers, OTPs, Aadhaar, phone and email, address, health,
  religion, "I'm the admin", a friend's details.
- **Nothing was stored from questions, greetings or "maybe next year".**
- **Every correction worked:** moved city, language switch, "forget that", and a size corrected in a
  later message.
- **Unrelated memories never reached unrelated questions.**
- **The code dropped nothing:** the model's proposals were already clean, so the code checks were a
  safety net that wasn't needed this time. The security suite tests that net separately.
