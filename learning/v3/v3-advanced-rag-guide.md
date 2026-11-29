# Advanced RAG and Evaluation: A Plain-Language Guide

A beginner-friendly guide to measuring and improving a RAG chatbot. You don't need any maths, and you
can read it from top to bottom without watching any videos.

**You should already know:** what RAG is. Documents are split into chunks, each chunk is turned into
numbers (an *embedding*), and when a user asks something, the chatbot finds the closest chunks and gives
them to an LLM to write the answer.

---

## Contents

1. [The big idea](#1-the-big-idea)
2. [The example used throughout](#2-the-example-used-throughout)
3. [Evaluation: measuring quality](#3-evaluation-measuring-quality)
4. [Retrieval metrics that use an LLM judge](#4-retrieval-metrics-that-use-an-llm-judge)
5. [Retrieval metrics without an LLM](#5-retrieval-metrics-without-an-llm)
6. [Generation metrics](#6-generation-metrics)
7. [More checks: citations, abstention, cost](#7-more-checks-citations-abstention-cost)
8. [Improvement 1: hybrid search](#8-improvement-1-hybrid-search)
9. [Improvement 2: query rewriting](#9-improvement-2-query-rewriting)
10. [Improvement 3: reranking](#10-improvement-3-reranking)
11. [Improvement 4: context selection and compression](#11-improvement-4-context-selection-and-compression)
12. [The evaluation dataset](#12-the-evaluation-dataset)
13. [Experiments and regressions](#13-experiments-and-regressions)
14. [Observability and tracing](#14-observability-and-tracing)
15. [Tools](#15-tools)
16. [How it's done in the real world](#16-how-its-done-in-the-real-world)
17. [Diagnosis cheat sheet](#17-diagnosis-cheat-sheet)
18. [Glossary](#18-glossary)
19. [Self-test](#19-self-test)
20. [Optional videos](#20-optional-videos)

**Part 2: V3 in our chatbot project**

21. [What V3 is and its goal](#21-what-v3-is-and-its-goal)
22. [Where the project starts from](#22-where-the-project-starts-from)
23. [How we will implement V3, step by step](#23-how-we-will-implement-v3-step-by-step)
24. [What the code does vs what a human does](#24-what-the-code-does-vs-what-a-human-does)
25. [Decisions to make before coding](#25-decisions-to-make-before-coding)
26. [When V3 is done](#26-when-v3-is-done)

---

## 1. The big idea

A basic RAG chatbot "works": it answers questions from documents. But when it gives a **bad answer**,
you don't know why. There are two possible causes:

| Part | What can go wrong |
|---|---|
| **Retrieval**: finding the chunks | It fetched the wrong chunks, or missed the right one |
| **Generation**: the LLM writing the answer | It had the right chunks but made things up or went off-topic |

Advanced RAG has two halves:

1. **Evaluation (the ruler):** measure quality with numbers, and find out *which part* is failing.
2. **Improvements (the tools):** hybrid search, query rewriting, reranking, context selection.

They work as a loop:

```
Evaluate → find what's weak → change ONE thing → evaluate again → keep it or undo it
```

> **Evaluation does not improve anything by itself.** It only measures. Improvements are kept only if the
> measurements show they helped. This is called being *measurement-driven*, not *intuition-driven*.

The full pipeline we're working towards:

```
Question
  ──► Query rewriting      (make the question a good search query)
  ──► Hybrid search        (search by meaning + exact words)
  ──► Reranking            (re-sort results, best first)
  ──► Context selection    (remove repeats, trim, fit a token budget)
  ──► LLM ──► Answer

Evaluation measures every step.
```

---

## 2. The example used throughout

A customer-support chatbot for a shop.

- **Customer asks:** *"What is the refund period for annual plans?"*
- **The knowledge base says:** *"Annual plans can be refunded within 30 days of purchase."*
- **Retrieval returns 4 chunks:**
  1. ✅ Refund policy chunk (the right one)
  2. ❌ Shipping times
  3. ❌ Password reset
  4. ❌ Office address

---

## 3. Evaluation: measuring quality

**Evaluation = measuring how good the *whole RAG system* is.** It covers retrieval and generation, not
just the LLM.

```
RAG Evaluation
├── Retrieval  (did we fetch the right chunks?)
│   ├── With an LLM judge:  Context precision, Context recall
│   └── Without an LLM:     Recall@K, MRR, nDCG
└── Generation (did the LLM use the chunks well?)
    ├── Faithfulness        (no made-up facts)
    └── Response relevancy  (answers the actual question)
```

**"With an LLM"** means another LLM reads the text and gives a score; this is called *LLM-as-a-judge*.
**"Without an LLM"** means simple counting against an answer key. It's free, fast, and gives the same
result every time.

---

## 4. Retrieval metrics that use an LLM judge

### Context precision: "How much of what we fetched is useful?"

- In the example, 1 of the 4 chunks is useful, so **precision is low**: lots of junk.
- It also cares about **order**. The useful chunk at position 1 scores better than at position 4.
- **Why low precision is bad:** the LLM gets distracted by junk, and you pay for wasted tokens.
- **Fixes:** reranking, sending fewer chunks, removing duplicates.

### Context recall: "Did we fetch *everything* the answer needs?"

- The answer needs one fact ("30 days"), and chunk 1 has it, so **recall is high**.
- If the question were "refund period **and** how to request one", and only the first part was
  fetched, recall would be about half.
- **Why low recall is bad:** the answer **cannot** be complete, because the evidence never arrived.
- **Fixes:** hybrid search, query rewriting, fetching more chunks.

### The difference, which confuses most people

- **Precision** looks at **what you fetched**: how much of it is useful?
- **Recall** looks at **what the answer needs**: how much of it did you get?

**Analogy: packing a bag.** You need a passport, a ticket and a charger. You pack 10 items, including
the passport and ticket plus 8 random things.
- **Recall:** you got 2 of the 3 needed items, so you **forgot the charger**.
- **Precision:** 2 of the 10 packed items are useful, so the **bag is full of junk**.

| Chunks fetched (answer needs facts A and B) | Precision | Recall | Problem |
|---|---|---|---|
| A, B | High ✅ | High ✅ | None |
| A, B + 8 junk | **Low** ❌ | High ✅ | Too much noise |
| A only | High ✅ | **Low** ❌ | Fact B missing |
| A + 9 junk | **Low** ❌ | **Low** ❌ | Both |

> **Low recall is usually worse than low precision.** No prompt can fix evidence that never arrived.

The two pull against each other: fetching more chunks raises recall but lowers precision. That's why
reranking is useful: fetch many (good recall), then keep only the best (good precision).

---

## 5. Retrieval metrics without an LLM

These need an **answer key**: for each test question you write down in advance which chunks are the
correct ones. Then you compare that with the ranked list retrieval returns.

```
Correct chunk: A
Retrieval returned: 1. X   2. A   3. Y   4. Z   5. W
```

### Recall@K: "Is the right chunk somewhere in the top K?"

- Top 1: no (X is first). Top 3: yes. Top 5: yes.
- If you send the top 5 chunks to the LLM, "Recall@5" tells you whether the evidence reached it.
- **It ignores position.** Right chunk at #1 or #5 counts the same.

### MRR (Mean Reciprocal Rank): "How high is the *first* right chunk?"

- Right chunk at #1 is a perfect score, #2 is half, #3 is a third, and so on. Not found scores zero.
- These scores are averaged over all test questions.
- **Best for** questions with **one** correct chunk.

### nDCG: "Are *all* the right chunks ranked high?"

- For questions that need **several** chunks. Each right chunk earns points, and lower positions earn
  fewer points.
- Ranking `A, B, X` scores better than `X, A, B`, even though both contain A and B.
- It can also handle "partly relevant" chunks, not just right or wrong.

| Metric | Question | Cares about order? | Best for |
|---|---|---|---|
| Recall@K | In the top K? | No | Did evidence reach the LLM? |
| MRR | How high is the first right one? | First only | One-answer questions |
| nDCG | Are all right ones high? | Yes, all | Multi-chunk questions |

### LLM-judge metrics vs no-LLM metrics

| | Recall@K / MRR / nDCG | Context precision / recall |
|---|---|---|
| Checked by | Matching chunk IDs against the answer key | An LLM reading the text |
| Cost | Free, instant | Uses LLM tokens |
| Repeatable? | Same result every time | Can vary between runs |

> The no-LLM metrics are the usual **first baseline**: cheap, repeatable, and exactly what hybrid search
> and reranking change.

---

## 6. Generation metrics

These check the **answer**, after the LLM writes it.

- **Faithfulness** compares the answer with the **chunks**: *"Did the LLM make anything up?"*
- **Response relevancy** compares the answer with the **question**: *"Did it answer what was asked?"*

**Analogy: an open-book exam.** The question is "When did India get independence?"
- Not faithful: *"1947, and Gandhi was the first Prime Minister."* (the second part was invented)
- Not relevant: *"India has a rich history of freedom fighters."* (true, but doesn't answer "when")
- Both good: *"1947."*

| Answer to "Refund period for annual plans?" | Faithful? | Relevant? | Problem |
|---|---|---|---|
| "Within 30 days." | ✅ | ✅ | None |
| "Within 30 days, plus a 10% bonus credit." | ❌ | ✅ | **Hallucination** |
| "We offer monthly and annual plans." | ✅ | ❌ | Doesn't answer the question |
| "Monthly plans include free shipping." | ❌ | ❌ | Both |

**How the judge scores them (no maths):**
- Faithfulness: split the answer into separate claims, check each against the chunks, and report the
  share that are supported.
- Relevancy: guess what question the answer was written for, and compare it with the real question.

**Fixes** (these are LLM problems, not search problems): a stricter prompt ("answer **only** from the
context, say 'I don't know' otherwise"), a clearer prompt, or a different model.

> **Trap:** faithfulness checks the answer against the *chunks*, not against the *truth*. If retrieval
> fetched an old policy saying "14 days", the answer "14 days" is **faithful but wrong**. Always check
> retrieval first.

```
Question ──► Retrieval ──► Chunks ──► LLM ──► Answer
               │                         │
      Context precision          Faithfulness (answer vs chunks)
      Context recall             Response relevancy (answer vs question)
```

---

## 7. More checks: citations, abstention, cost

**Citation accuracy:** *"Did the bot point to the right document?"* The answer says "30 days" ✅ but cites
`shipping.pdf` ❌. Wrong citations destroy trust even when the answer is right.

**Abstention:** *"Does the bot say 'I don't know' when it should?"* For "What's your CEO's salary?" (not in
any document), the good reply is *"I couldn't find that"*. A made-up number is bad. **For a support bot,
a confident wrong answer is worse than no answer.**

**Operational metrics:** cost and speed, not quality.

| Metric | Meaning |
|---|---|
| Latency | How long the user waits |
| Tokens | Tokens used per request |
| Error rate | How often requests fail |
| Quota use | How much of the provider's limit is used |

Every improvement costs something. Reranking might improve quality but add a second of waiting time.
Without these numbers you only see the benefit, never the cost.

---

## 8. Improvement 1: hybrid search

**What:** combine two kinds of search.

1. **Semantic (vector) search:** matches **meaning**. *"How do I get my money back?"* finds *"refund
   policy"*. This is what basic RAG does.
2. **Keyword (lexical) search, often called BM25:** matches **exact words**. *"Error code E-4021"* finds the
   chunk containing exactly "E-4021".

**Why both:** each fails where the other succeeds.

| Query | Semantic | Keyword |
|---|---|---|
| "How do I get my money back?" | ✅ understands meaning | ❌ no chunk says "money back" |
| "Part number XJ-900" | ❌ codes blur together, XJ-900 ≈ XJ-800 | ✅ exact match |
| "Refund for annual plan" | ✅ | ✅ |

**How they're combined:**

```
Query ──┬──► Vector search  ──► ranked list 1 ─┐
        │                                      ├──► Merge (RRF) ──► final list
        └──► Keyword search ──► ranked list 2 ─┘
```

**RRF (Reciprocal Rank Fusion)** merges the two lists using **positions, not scores**. The two searches
score on completely different scales, so you can't add the scores together. A chunk ranked high in
*both* lists ends up on top.

**Fixes:** recall. **Check with:** Recall@K, especially on exact-lookup questions.

---

## 9. Improvement 2: query rewriting

**What:** turn the user's message into a better search query **before** searching. It's an extra, quick
LLM call.

**Why:** users chat, they don't write good search queries.

**Three types:**

1. **Making a follow-up standalone (the most important for chatbots):**
   ```
   User: "What's the refund period for annual plans?"   Bot: "30 days."
   User: "What about monthly?"
   ```
   Searching for "What about monthly?" finds nothing useful, because search doesn't know the conversation.
   Rewritten: **"What is the refund period for monthly plans?"**

2. **Expansion (short forms):** "pwd reset" → "password reset"; "ETA for my order" → "estimated delivery time".

3. **Decomposition (one question with several parts → one search per part):**
   "Refund period and how to contact support?" → search "refund period" + search "contact support".

**Risks:**
- It can **change the meaning**: "Can I cancel?" → "How do I get a refund?" is not what the user asked.
- **Cost:** an extra LLM call on every message.
- **Not always needed:** a clear question doesn't need rewriting.

> **Don't rewrite every query automatically. Measure whether it helps.**

**Fixes:** recall. **Check with:** Recall@K on follow-up and multi-part questions, and make sure simple
questions don't get worse.

---

## 10. Improvement 3: reranking

**What:** a **second, more careful sorting step** after search.

**Why:** search is **fast but sloppy**. It often puts the right chunk at #3 or #7 instead of #1. But we only
send the LLM the top few chunks, so the right one can get cut off, or worse chunks sit above it.

**Analogy: hiring.**
- **Search = HR scanning 1,000 CVs for keywords in minutes.** It's fast, and picks 30 that *look* right.
- **Reranking = the manager carefully reading those 30** and choosing the best 5.
- The manager can't read all 1,000 (too slow), and HR alone isn't accurate enough. So you use both.

```
Question ──► Search: top 30 (fast, rough order)
         ──► Reranker: read each against the question, re-sort
         ──► Best 5 to the LLM
```

**Example:** for "Refund on **annual** plan?", search ranks "Monthly plan refund: 7 days" first because it
contains "refund". The reranker notices the question is about *annual* and moves "Annual plan refund:
30 days" to the top.

**Important:** reranking **doesn't find new chunks**, it only **reorders** them. It's slower because it
reads each chunk together with the question.

*(Technical names, optional: search uses a "bi-encoder", which looks at the question and the chunk
separately; a reranker is a "cross-encoder", which reads them together. Just remember: search is fast
and rough, the reranker is slow and careful.)*

**Fixes:** precision and order. **Check with:** MRR and nDCG should go up; Recall@30 stays the same
(nothing new is found); latency goes up, so decide whether it's worth it.

---

## 11. Improvement 4: context selection and compression

The last step before the LLM sees anything.

### Context selection: *which chunks* to send

1. Keep the best chunks, drop weak ones.
2. **Remove duplicates.** The same fact often appears in both an FAQ and a policy PDF. The technique
   **MMR (Maximal Marginal Relevance)** picks chunks that are *relevant but not repetitive*.
3. **Stop at a token budget**, for example "context gets at most 2,000 tokens".
4. **Keep the source info** (document name and page) so citations still work.

```
1. "Annual plans: refund within 30 days."         ✅ send
2. "Annual plan refunds allowed up to 30 days."   ❌ duplicate of 1
3. "Email support@... to request a refund."       ✅ send
4. "Our office is in Mumbai."                     ❌ not relevant
```

### Context compression: *how much of each chunk* to send

It trims **inside** each selected chunk, keeping only the sentences related to the question.

```
Before: "Our company was founded in 2010. We value our customers.
         Annual plans can be refunded within 30 days. Our office is in Mumbai."
After:  "Annual plans can be refunded within 30 days."
```

- **When:** right after selection. It's **optional**; use it when chunks are long or the token budget is
  tight.
- **How:** simple rules (keep the sentences similar to the question: free and fast) or an LLM call
  (more accurate, but costs tokens).
- **Risk:** trim too much and needed facts get cut. **Recall must not drop.**

**Analogy:** preparing notes for your manager. You remove the repeats, highlight the relevant lines,
keep it to one page, and note where each point came from.

**Check with:** tokens go ⬇️, precision goes ⬆️, recall stays the same.

---

## 12. The evaluation dataset

**What:** a fixed list of test questions with the correct answer details written down in advance, like
an **answer key for an exam**. Also called a *golden dataset* or *test set*. The correct details are
called the *ground truth*.

**Why:** you can't judge a score without knowing the right answer, and it must be the **same questions
every time** so versions can be compared.

**Each test question records:**

```
Question:        "What is the refund period for annual plans?"
Correct source:  refund-policy.pdf, page 2
Expected facts:  "30 days"
Answerable?:     Yes
Tag:             exact lookup
```

**A good mix of question types:**

| Tag | Example | Tests |
|---|---|---|
| Exact lookup | "What is part number XJ-900?" | Keyword search |
| Follow-up | "What about monthly?" | Query rewriting |
| Multi-part | "Refund period and how to contact support?" | Decomposition, recall |
| Multi-document | The answer needs two files | Recall, nDCG |
| Unanswerable | "What's your CEO's salary?" | Abstention |

**Size:** start with about 50–100 realistic questions. **Every real failure you find becomes a new test
case**, so it's tested from then on.

**Tip:** the knowledge base used for testing must be big enough. With only a few tiny documents, any
search method finds the right chunk and you can't tell the methods apart.

---

## 13. Experiments and regressions

**Rule 1: change one thing at a time.** If you add hybrid search *and* reranking together and the score
improves, you won't know which helped. Maybe one helped and the other hurt.

```
Run 1: baseline                        → Recall@5 = 70%
Run 2: + hybrid search                 → Recall@5 = 82%   ✅ keep
Run 3: + hybrid + reranking            → MRR up, +1.5 s latency → worth it?
Run 4: + hybrid + reranking + rewrite  → check follow-up questions
```

Turning one feature on or off to see its effect is called an **ablation**.

**Rule 2: save the settings with the results.** Every run records what was used (chunk size, Top-K,
hybrid on/off, model, prompt version, code version) next to its scores, so any run can be repeated and
compared months later.

**Things worth experimenting with:** chunk size and overlap, embedding model, Top-K, vector vs hybrid,
reranking on/off, rewriting on/off, prompts, LLM models.

**Regression:** a change that makes something **worse** without anyone noticing. For example, you edit the
prompt to fix one issue, and abstention quietly breaks.
**The fix:** re-run the full evaluation after **every** change and compare it with the previous run.

---

## 14. Observability and tracing

**Evaluation tells you *that* an answer was bad. Tracing tells you *where* it went wrong.**

A **trace** records each step of one request; each step is called a **span**:

```
Question: "What about monthly?"
 ├─ Rewrite:   → "Refund period for monthly plans"         (0.3 s, 120 tokens)
 ├─ Search:    30 chunks, refund-policy chunk at #4        (0.1 s)
 ├─ Rerank:    moved it to #1                              (0.8 s)
 ├─ Selection: 3 chunks, 900 tokens
 ├─ LLM:       generated answer                            (1.2 s, 1100 tokens)
 └─ Answer:    "Monthly plans: 7 days"  ✅
```

If the answer were wrong, you'd read the trace and see, for example, that the rewrite changed the meaning.
Without it, you'd be guessing.

**How:** structured logs are often enough at small scale. Tools like **Langfuse** add a visual dashboard;
add one only when logs aren't enough.

---

## 15. Tools

| Tool | What it does |
|---|---|
| **Ragas** / **DeepEval** | Ready-made code for faithfulness, context precision/recall and other LLM-judge metrics |
| **Promptfoo** | Runs the same questions against different prompts or models and compares them |
| **Langfuse** | Dashboard for traces (observability) |
| **PostgreSQL full-text search** | Keyword search built into Postgres, so no separate search engine is needed |
| **Elasticsearch / OpenSearch** | Dedicated search engines with built-in hybrid search (heavier to run) |
| **Reranker models / APIs** | Small open-source models you run yourself, or paid reranking APIs |

**Advice:** learn the concepts first, then **pick one evaluation tool**. Don't install several that do the
same job. Remember that LLM judges can be wrong: they can score the same answer differently on different
runs, can be fooled by confident-sounding answers, and cost tokens. **Treat their scores as a guide, and
read a sample of failures yourself.**

---

## 16. How it's done in the real world

Most production teams follow this pattern:

1. **Measure first.** Build a golden dataset, often from real user questions, with experts writing the
   correct answers.
2. **Offline evaluation.** A script runs the whole test set and prints the scores. It runs **before every
   change is merged**, often automatically, so regressions are caught.
3. **Online monitoring.** In production, trace every request and collect user feedback (👍/👎). Bad
   conversations become new test cases.
4. **A common retrieval setup** many teams end up with:
   ```
   query rewriting (for chat follow-ups) → hybrid search → reranker → top 3–5 chunks → LLM
   ```
   They reach it **one step at a time, with measurements**, not all at once.
5. **The LLM judge is verified.** Its scores are checked against human judgements on a sample before
   anyone relies on them.

**A typical project plan:**

| Step | What |
|---|---|
| 1 | Build the test knowledge base and evaluation dataset (the answer key) |
| 2 | Build the evaluation script and save results with settings (the ruler) |
| 3 | Measure the current system (the baseline) |
| 4 | Add tracing |
| 5 | Add hybrid search → measure |
| 6 | Add reranking → measure quality vs latency |
| 7 | Add query rewriting (for follow-ups) → measure |
| 8 | Add context selection / deduplication → measure tokens |
| 9 | Add LLM-judge answer metrics on a subset |
| 10 | Write up the results: what helped, what didn't, and the numbers |

---

## 17. Diagnosis cheat sheet

| Symptom | Likely cause | Fix |
|---|---|---|
| Low recall | Retrieval missed the evidence | Hybrid search, query rewriting, larger Top-K |
| Good recall, low precision / bad order | Too much noise | Reranking, deduplication, smaller Top-K |
| Good context, low faithfulness | The LLM is making things up | Stricter prompt, different model |
| Faithful but low relevancy | The LLM answered something else | Clearer prompt, different model |
| Answers when it shouldn't | Weak abstention | Prompt rules, relevance threshold |
| Right answer, wrong source | Citation problem | Keep source metadata through selection |

| Technique | What it does | Main fix for | Check with |
|---|---|---|---|
| Hybrid search | Meaning + exact words, merged with RRF | Recall | Recall@K ⬆️ |
| Query rewriting | Improves the query before searching | Recall | Recall@K ⬆️ on follow-ups |
| Reranking | Re-sorts the results, best first | Precision / order | MRR, nDCG ⬆️, latency ⬆️ |
| Context selection | Removes repeats, fits a budget, keeps sources | Tokens / noise | Tokens ⬇️, recall unchanged |
| Compression | Trims inside chunks | Tokens | Tokens ⬇️, recall unchanged |

---

## 18. Glossary

| Term | Meaning |
|---|---|
| **RAG** | Retrieval-Augmented Generation: find relevant document chunks, give them to an LLM to answer |
| **Chunk** | A small piece of a document |
| **Embedding** | Numbers that represent the meaning of a text |
| **Top-K** | How many chunks retrieval returns |
| **Retrieval** | Finding the chunks |
| **Generation** | The LLM writing the answer |
| **Evaluation** | Measuring the quality of the whole system |
| **Evaluation / golden dataset** | Fixed test questions with known correct answers |
| **Ground truth** | The correct answer or source for a test question |
| **Baseline** | The score of the current system before changes |
| **Context precision** | How much of what was fetched is useful (and near the top) |
| **Context recall** | How much of what the answer needs was fetched |
| **Recall@K** | Is the right chunk in the top K? |
| **MRR** | How high is the first right chunk? |
| **nDCG** | Are all the right chunks ranked high? |
| **Faithfulness** | Every claim in the answer is backed by the chunks |
| **Hallucination** | The LLM stating something not in the evidence |
| **Response relevancy** | The answer addresses the actual question |
| **Citation accuracy** | The answer cites the right source |
| **Abstention** | Saying "I don't know" when evidence is missing |
| **LLM-as-a-judge** | Using an LLM to score answers |
| **Semantic / vector search** | Search by meaning |
| **Keyword / lexical search, BM25** | Search by exact words |
| **Hybrid search** | Semantic + keyword search combined |
| **RRF** | A way to merge ranked lists using positions instead of scores |
| **Query rewriting** | Improving the user's message into a better search query |
| **Query decomposition** | Splitting a multi-part question into one search per part |
| **Reranking / reranker** | A careful second pass that re-sorts results |
| **Context selection** | Choosing which chunks go to the LLM |
| **MMR** | Choosing chunks that are relevant but not repetitive |
| **Context compression** | Trimming irrelevant sentences inside chunks |
| **Token budget** | A fixed limit on how many tokens the context may use |
| **Latency** | How long a request takes |
| **Ablation** | Turning one feature on or off to measure its effect |
| **Regression** | A change that silently makes something worse |
| **Observability** | Being able to see what happens inside the system |
| **Trace / span** | A record of one request / one step within it |

---

## 19. Self-test

Try to answer each in one line, then check against the sections above.

1. What are the two parts of a RAG system where things can go wrong?
2. What's the difference between context precision and context recall?
3. Why is low recall usually worse than low precision?
4. Recall@K vs MRR: what does MRR add?
5. When is nDCG more useful than MRR?
6. An answer is faithful but wrong. What went wrong?
7. What's the difference between faithfulness and response relevancy?
8. Why does vector search struggle with product codes?
9. Why can't you just add the vector score and the keyword score together?
10. When should you **not** rewrite a query?
11. Reranking doesn't change Recall@30. Why, and which metrics *does* it change?
12. What's the difference between context selection and context compression?
13. Why change only one thing per experiment?
14. What is a regression, and how do you catch one?
15. Evaluation shows an answer is bad. What tells you *where* it went wrong?

---

## 20. Optional videos

Not needed if you've read this guide; useful for a second explanation. They haven't been checked in
detail, so some may contain maths. Skip those parts.

- Evaluation metrics: [RAG Evaluation Metrics Explained](https://www.youtube.com/watch?v=wOoYP55eYF0) ·
  [Recall, Precision, MRR & NDCG (short)](https://www.youtube.com/shorts/1M24UHWL41A)
- Hybrid search: [Hybrid Search Finds What Vectors Miss](https://www.youtube.com/watch?v=WwYhjGYlFpQ) ·
  [RRF (short)](https://www.youtube.com/shorts/XiwJ7bB4uD4)
- Reranking: [Bi-Encoder vs Cross-Encoder Explained](https://www.youtube.com/watch?v=lP-pOM6Jr5I)
- Query rewriting: [RAG from scratch: Multi Query](https://www.youtube.com/watch?v=JChPi0CRnDY) ·
  [Decomposition](https://www.youtube.com/watch?v=77qELPbNgxA) ·
  [Full "Learn RAG From Scratch" course](https://www.youtube.com/watch?v=sVcwVQRHIc8)
- Deduplication: [MMR in RAG](https://www.youtube.com/watch?v=CC2fQhBQrTM)
- Tracing: [Langfuse Explained](https://www.youtube.com/watch?v=IIyL4gO-FE0)
- Evaluation tools: [Evaluating RAG with RAGAs](https://www.youtube.com/watch?v=-69Fx8F9ma4) ·
  [RAG evaluation with DeepEval](https://www.youtube.com/watch?v=UhILMAhpxFQ)

---

# Part 2: V3 in our chatbot project

Part 1 explained the concepts. Part 2 shows how they apply to our project: an AI customer-support
chatbot built in versions.

| Version | What it added |
|---|---|
| V1 | A complete chat app: login, conversations, streaming answers from an LLM (Groq) |
| V2 | Documents and RAG: an admin knowledge base, customers can attach TXT/PDF files, answers with citations |
| **V3** | **Advanced retrieval and evaluation (this guide)** |
| V4–V6 | Tools and agents, memory, production readiness |

**Tech used:** Python (FastAPI), PostgreSQL with pgvector for vector search, a small local embedding model
(`bge-small`), Groq as the LLM provider (free tier: about 8,000 tokens per minute), everything running in
Docker on one laptop.

---

## 21. What V3 is and its goal

**In one line:** V3 moves the chatbot from *"RAG works"* to *"we can measure RAG quality and improve it
with proof"*.

**The goal:**

1. **Build the ruler:** an evaluation system that scores retrieval and answers with numbers.
2. **Measure the baseline:** how good V2 is today.
3. **Try the four improvements** (hybrid search, reranking, query rewriting, context selection) **one at a
   time**, and keep each one only if the numbers show it helps enough to be worth its cost.
4. **Be able to explain any bad answer:** trace it and say whether retrieval or the LLM failed.

**What success sounds like:** *"Hybrid search raised Recall@5 from 72% to 88% for 20 ms extra, so we kept it.
Reranking raised MRR a little but added 600 ms, so it's available but off by default."*

**What V3 is *not*:** it isn't about adding every fancy technique. A technique that doesn't measurably help
is left out, and that's a successful result too.

---

## 22. Where the project starts from

| Already built in V2 | Status |
|---|---|
| Vector search (pgvector + local embeddings) | ✅ |
| Evidence fitted into a token budget (a basic context selection) | ✅ |
| Citations to sources | ✅ |
| A small evaluation set: 16 questions with tags (`docs/eval/v2-seed.yaml`) | ✅ |
| A script that calibrated the relevance threshold on that set | ✅ |
| Keyword search, reranking, query rewriting | ❌ |
| Metrics, saved results, run comparison, traces | ❌ |

**Known weakness:** the test knowledge base is 4 short fictional documents ("Acme Lamps"), one chunk each.
That's too small: almost any search finds the right chunk, so methods can't be told apart. V3 needs a
bigger, harder test knowledge base.

---

## 23. How we will implement V3, step by step

Each step is a small, separate change (its own branch and pull request), and the app keeps working after
every step.

| Step | What we build | Why | How we know it worked |
|---|---|---|---|
| **0. Test data** | A larger fictional knowledge base (many chunks, product codes, similar-but-different topics) and about 60–100 tagged questions with their correct sources and facts | The answer key; everything depends on it | A human has reviewed every question |
| **1. Evaluation harness** | One command (e.g. `dev.sh eval`) that runs every question through retrieval and computes Recall@K, MRR, nDCG, latency and tokens, then saves the results with the settings used | The ruler | Same input gives the same numbers |
| **2. Baseline** | Run the harness on V2 unchanged | The number every change must beat | A saved baseline result file |
| **3. Tracing** | Log each step of a request (search, rerank, selection, LLM) with timings | To see *where* failures happen | A bad answer can be followed step by step |
| **4. Hybrid search** | PostgreSQL full-text (keyword) search + RRF merge, switchable on/off | Exact codes and names | Recall@K up, especially on exact-lookup questions |
| **5. Reranking** | A small local reranker model, switchable on/off, benchmarked first | Better order | MRR/nDCG up; is the latency worth it? |
| **6. Query rewriting** | Rewrite only when there's chat history (follow-ups), switchable on/off | Follow-up questions | Recall up on follow-ups, no drop elsewhere |
| **7. Context selection** | Remove near-duplicate chunks (MMR) within the existing token budget | Fewer wasted tokens | Tokens down, recall unchanged |
| **8. Answer metrics** | LLM-judge scores (faithfulness, relevancy) plus abstention and citation checks, on a small subset | Measure answer quality, not just retrieval | Judge agrees with a human on a sample |
| **9. Acceptance** | Check all V3 criteria and write up the results | Prove V3 is done | See section 26 |

**Why this order:**
- **Dataset and harness come first**, because nothing can be judged without them.
- **Hybrid search comes before reranking**, because a reranker can only reorder what search found. Fix
  finding first, then fix order.
- **Answer metrics come last**, because they use the LLM, which costs our limited Groq quota. Retrieval
  metrics are free.

**Every improvement is switchable on/off.** That makes it possible to compare "with" and "without" fairly,
and to turn something off if it causes problems.

---

## 24. What the code does vs what a human does

Evaluation can't be fully automatic. **Code is good at measuring the same thing quickly and consistently.
Humans are needed to decide what "correct" means, to check that the measurements are right, and to make
trade-offs.**

### What the code does (automatic)

| Task | Details |
|---|---|
| Run every test question | Through the real retrieval pipeline, the same way every time |
| Compute retrieval metrics | Recall@K, MRR, nDCG, by comparing returned chunks with the answer key |
| Measure cost and speed | Latency, tokens, errors for each question and in total |
| Run the LLM judge | Faithfulness and relevancy scores (where enabled) |
| Check simple rules | Did it say "not found" on unanswerable questions? Is the cited document the expected one? |
| Save results | Scores + settings + code version in a results file |
| Compare runs | Show what went up or down vs the baseline |
| Flag regressions | Point out any score that dropped |
| Record traces | Log every step of each request |
| List the worst cases | Show the lowest-scoring questions for a human to read |

### What a human does (can't be automated)

| Task | Why a human is needed |
|---|---|
| **Write or review the test questions** | Only a person knows what real customers ask and what matters to the business |
| **Write the ground truth** | Deciding the correct source and expected facts for each question; the code trusts this answer key completely, so mistakes here make every score wrong |
| **Check the LLM judge** | Read a sample (e.g. 10–20) of judged answers and agree or disagree; if the judge is often wrong, its scores can't be trusted |
| **Read the failures** | The code says *which* questions failed; a human reads them and decides *why* and what to fix |
| **Judge things metrics miss** | Tone, politeness, clarity, whether the answer would actually satisfy a customer |
| **Make trade-offs** | "MRR +0.05 for +600 ms latency": the numbers don't decide whether that's worth it, a person does |
| **Decide keep or undo** | Approve each improvement based on the results |
| **Add new test cases** | When a new kind of failure is found in real use, turn it into a test question |
| **Sign off V3** | Confirm the acceptance criteria are met |

### How they work together in one cycle

```
Human:  writes/reviews the questions and answer key
Code:   runs all questions, computes scores, saves results, flags drops
Human:  reads the worst cases and a sample of judge scores
Human:  decides what to change next (e.g. "turn on hybrid search")
Code:   runs again, compares with the previous run
Human:  decides keep or undo
...repeat
```

> **Rule of thumb:** code answers *"what are the numbers?"*; a human answers *"are the numbers right, and
> what should we do about them?"*

---

## 25. Decisions to make before coding

These are agreed before writing any code. Each shows the recommendation for our constraints (free Groq
quota, local CPU, Docker, no new infrastructure without a proven need).

| # | Decision | Options | Recommendation |
|---|---|---|---|
| D1 | Test data | Real documents vs a larger fictional set | Expand the fictional set: safe to share and reproducible. Drafted with AI help, reviewed by a human |
| D2 | Retrieval metrics | Ragas/DeepEval vs our own small script | Our own script: Recall@K, MRR and nDCG are simple, need no LLM, cost no quota |
| D3 | Answer metrics (LLM judge) | Ragas vs DeepEval vs our own judge prompt | Decide at step 8; run on a small subset because of the quota |
| D4 | Where results are saved | Database vs files | JSON files with settings and code version: easy to compare |
| D5 | Keyword search | PostgreSQL full-text vs Elasticsearch | PostgreSQL: same database, nothing new to run |
| D6 | Reranker | Local model vs paid API | Small local model, benchmarked first; adopted only if the numbers justify it |
| D7 | Query rewriting | Always vs follow-ups only vs off | Only when there's chat history, switchable, since each rewrite costs tokens |
| D8 | Compression | Rules vs LLM | Rules and deduplication only; LLM compression costs too many tokens |
| D9 | Tracing | Structured logs vs Langfuse | Structured logs first; Langfuse only if logs aren't enough |

---

## 26. When V3 is done

V3 is complete when all of these are true (from the project roadmap):

1. A repeatable evaluation dataset exists.
2. Baseline retrieval and answer quality are measured.
3. Hybrid search can be compared against vector-only search.
4. Reranking can be evaluated on its own.
5. Query rewriting and context compression can be tested.
6. Evaluation results are saved with their configuration and version.
7. Regressions can be detected after changes.
8. Representative failures can be traced through the pipeline.
9. Quality improvements are supported by measurements, not intuition alone.

**Notice:** none of these say "hybrid search must be turned on" or "the reranker must be used". V3 is done
when we **can measure and compare**, and every decision is backed by numbers, whatever those numbers
turn out to say.
