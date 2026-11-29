# Human review checklist (Kartivo evaluation)

The code trusts the fact sheet, the documents and the answer keys completely. If they are wrong, every
score is wrong. These checks are done by people (the two owners), and recorded here.

## A. Before the first baseline (one time)

Split the work: one person takes documents 1–10 and cases from groups 1–2, the other takes 11–20 and
groups 3–4 plus the cross cases. Then swap 10 random items to double-check each other.

- [ ] **Fact sheet** (`fact-sheet.md`): the rules make sense together; nothing contradicts itself.
- [ ] **Each of the 20 documents** (`kb/`): every number, window, fee and SKU matches the fact sheet; no
      invented rule; reads like a real help page. (An independent AI review already found no number
      mismatches and its wording fixes were applied; this is the human pass.)
- [ ] **Each case in `dataset.yaml`:**
  - [ ] The question is something a real customer might ask.
  - [ ] `expected_sources` really are the documents that answer it (and no other document answers it
        better).
  - [ ] Each `evidence` quote is the passage that answers it.
  - [ ] `expected_facts` is the correct answer per the fact sheet.
  - [ ] Unanswerable cases are truly not answered anywhere in the documents.
- [ ] **Judge subset** (`judge-subset.yaml`): covers the case types you care about.

Record problems below and fix them (fact sheet first, then documents, then cases) before the baseline.

| Date | Reviewer | Item | Problem | Fixed in |
|---|---|---|---|---|
| | | | | |

## B. After every evaluation run

- [ ] Read the **10 worst retrieval cases** in the run report. For each: was the answer key right? Was it
      retrieval (wrong chunks) or the key? Write one line per case.
- [ ] For judged runs: check **at least 10** judge results, including the 3 lowest faithfulness scores
      (rubric: `judge-rubric.md`). Disagreement on more than 2 of 10 means the judge isn't trusted for
      that run.
- [ ] Compare with the previous run: any metric that dropped is a **regression**. Is it real?
- [ ] Decide **keep or undo** for the change being tested, and write the reason.
- [ ] Any new kind of failure seen in real use → add a case to `dataset.yaml` (and its evidence).

| Run | Date | Change tested | Worst cases checked | Judge agreement | Decision |
|---|---|---|---|---|---|
| | | | | | |

## C. V3 sign-off

- [ ] All 9 acceptance criteria in roadmap §24 are met, with links to the runs that show it.
- [ ] Both owners agree.
