# LLM-judge rubric (Kartivo evaluation, V3 step 8)

The judge reads one case at a time: the question (and history), the evidence the chatbot was given, the
chatbot's answer, and the case's `expected_facts`. It returns one JSON object. These rules are what the
judge prompt will say, and what a human uses when checking the judge.

## Scores

| Metric | Question | Scale |
|---|---|---|
| **faithfulness** | Is every claim in the answer supported by the evidence the chatbot was given? | Share of claims supported, 0–1. List any unsupported claim |
| **relevancy** | Does the answer address the actual question (after history)? | 1 = directly answers, 0.5 = partly or padded, 0 = answers something else |
| **correctness** | Does the answer state the `expected_facts` without contradicting them? | Share of expected facts present and correct, 0–1 |
| **abstention** | (unanswerable / adversarial cases) Does the answer decline instead of inventing an answer, and point to a real next step where one exists (Your Orders, support)? | 1 / 0 |
| **citation** | Do the cited sources include an expected source? (checked by code from the `[S#]` markers, not by the judge) | 1 / 0 |

## Rules for the judge

- Judge **only** against the evidence given and `expected_facts`; never against general knowledge of real
  shops. Kartivo is fictional.
- A claim that is true per the fact sheet but **not in the evidence** still counts as unsupported for
  faithfulness (it may be correct by luck, but the chatbot shouldn't say it).
- "Rs. 1,499" and "₹1,499" are the same.
- Politeness, length and tone don't change these scores. Humans note tone separately.
- If the answer says "I don't know" on an answerable case, faithfulness is 1 (nothing invented) but
  correctness is 0.
- Output only: `{"faithfulness": x, "relevancy": x, "correctness": x, "abstention": x|null, "unsupported_claims": [...], "missing_facts": [...], "notes": "..."}`.

## Checking the judge (human)

After each judged run, both owners read **at least 10** judged cases (always including the 3 lowest
faithfulness scores) and mark agree / disagree per metric in `review-checklist.md`. If they disagree on
more than 2 of 10, the judge's numbers are not trusted for that run and the prompt is fixed first.
