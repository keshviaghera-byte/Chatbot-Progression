# 09 · Lessons learned in V2

Real problems from building V2, in the same pattern as [v1/15](../v1/15-lessons-learned.md): **symptom → investigation → root cause → fix → general lesson**. They're grouped by where they happened.

---

## Browser and infrastructure

### 1. The message that vanished on plain HTTP (step 0)

**Symptom:** after moving the browser tests into Docker, **all 10** failed. The screenshot showed a created conversation with no message and no error.

**Investigation:** everything worked on `http://localhost`. In Docker the browser opens `http://web`. The only thing that differs is the **origin**.

**Root cause:** `crypto.randomUUID()` exists only in **secure contexts** (HTTPS, or `localhost`). On `http://web`, or a LAN address like `http://192.168.1.23:8080`, it is `undefined`, so calling it threw before the request was sent, inside a `void` promise nobody awaited.

**Fix:** a small `newUuid()` that falls back to `crypto.getRandomValues()`, which is available everywhere.

**Lesson:** test from the origin your users actually use. "Works on localhost" hides a whole class of browser rules (secure contexts, cookies, mixed content). And never fire-and-forget a promise that can fail silently.

### 2. The security headers that never reached the page (step 0)

**Symptom (found in an architecture review):** `index.html` had no `X-Frame-Options` or `nosniff`, although `nginx.conf` set them.

**Root cause:** nginx copies server-level `add_header` into a `location` **only if that location has no `add_header` of its own**. Adding `Cache-Control` to `location /` silently removed every security header from the page.

**Fix:** one `security-headers.conf` snippet, included in every location, checked with `curl -D -` on `/`, `/c/<id>`, `/assets/` and `/health/live`. The CSP joined it in step 7.

**Lesson:** configuration inheritance rules are surprising. Verify the response, not the config file.

### 3. The test stack that shut itself down (step 6)

**Symptom:** the browser tests ran for ten minutes and produced no output.

**Investigation:** `docker compose ps` showed every e2e container `Exited (0)` nine minutes earlier, and the Playwright runner only `Created`, never started.

**Root cause:** a new one-shot `seed` service (create the test admin) ran inside `up --abort-on-container-exit`. That flag stops **all** containers when **any** container exits. The seed finished successfully, so compose shut the stack down before the runner started, and the command waited forever.

**Fix:** run the steps explicitly: `up --wait` for the long-running services, then `run --rm seed`, then `run --rm runner`, and always `down -v` (decision #51).

**Lesson:** read what a flag means for *every* service it affects. A one-shot job and a "stop when anything exits" policy don't mix.

---

## Backend

### 4. The upload guard that broke the user object (step 3)

**Symptom:** after the upload guard refused a request (quota or rate limit), the error handling itself crashed with SQLAlchemy's `MissingGreenlet`.

**Root cause:** the guard called `rollback()` on the request's session. A rollback **expires** every object loaded in that session, including the current `User`. The next attribute access tried to reload it lazily, which async SQLAlchemy can't do implicitly.

**Fix:** don't roll back in the guard; it hadn't written anything, and the request's session cleans up on its own.

**Lesson:** in async SQLAlchemy, `rollback()` and `commit()` expire loaded objects. Know who owns the session, and leave its lifecycle to that owner.

### 5. A test that couldn't send a hostile filename (step 3)

**Symptom:** a test uploading a filename with control characters passed for the wrong reason: the server never received those characters.

**Root cause:** the test HTTP client (httpx) **percent-encodes** control characters in multipart filenames before sending, so the hostile input never reached our cleaner.

**Fix:** test `clean_filename` directly with the raw strings (a unit test), and keep the integration test for what the client *can* send.

**Lesson:** your test client may sanitise input on your behalf. Test hostile-input handling as close to the function as possible.

### 6. Dependency aliases built on aliases (step 1)

**Symptom:** a FastAPI dependency alias defined on top of another `Annotated` alias didn't resolve the way it read.

**Fix:** base every alias directly on the plain `User` type with its own `Depends(...)` (for example `AdminUser = Annotated[User, Depends(require_admin)]`, where `require_admin` itself depends on the current user).

**Lesson:** keep dependency aliases flat and explicit. Composition belongs in the dependency functions, not in stacked type aliases.

---

## Retrieval quality

### 7. The overlap that disappeared (step 4)

**Symptom:** a unit test found chunks without the promised 50-token overlap.

**Root cause:** oversized paragraphs were split at the full cap (480 tokens). When the overlap was then added in front, the chunk would exceed the cap, so the overlap was quietly dropped.

**Fix:** split oversized blocks at `cap − overlap`, so there's always room for the overlap (decision #44).

**Lesson:** when two limits interact, test the boundary where both apply at once.

### 8. The page that cleaning emptied (step 4)

**Symptom:** a short page disappeared completely from a document.

**Root cause:** header/footer removal drops lines repeated on at least half the pages. A page containing *only* such a line (a section divider, say) lost everything.

**Fix:** never remove a page's only content.

**Lesson:** a heuristic that is right on average needs a guard for the edge where it destroys data.

### 9. Calibrating the threshold instead of guessing (step 5)

**Symptom:** the first threshold (0.5) let in vaguely related passages; a stricter guess might drop good ones.

**Investigation:** a seed set of 16 questions with known answers (`docs/eval/v2-seed.yaml`) and a calibration script over the real model.

**Result:** at 0.58 one relevant passage already fell below the line; 0.55 kept every relevant passage and filtered the unrelated ones (decision #48). The fake embedder's scores aren't comparable, so tests use their own threshold (0.15).

**Lesson:** a threshold is a measurement. Write down the cases first, then pick the number they support.

### 10. The double space left by a removed citation (step 5)

**Symptom:** removing an invented `[S9]` left "…30 days  ." in the saved text.

**Fix:** the marker pattern includes the whitespace before it, so removing a marker removes its leading space too.

**Lesson:** when you delete tokens from text, decide what happens to the separators around them.

---

## Testing and process

### 11. Tests that knew the old prompt (step 5)

**Symptom:** V1 tests failed after the new prompt structure: the follow-up test, budget tests with exact numbers, and the expected default system prompt.

**Fix:** each was updated deliberately to the new contract (for example the budget numbers, now that the system message includes the platform rules), not loosened until it passed.

**Lesson:** when a change is *meant* to alter behaviour, a failing test is a checklist of everything affected. Update each assertion on purpose.

### 12. Pytest ran a helper as a test

**Symptom:** a mysterious extra "test" in the run.

**Root cause:** a helper function named `test_settings` was imported into a test module; pytest collects every top-level function whose name starts with `test`.

**Fix:** import it under another name (`settings_for_test`).

### 13. One edit, two places (found in the docs review)

**Symptom:** the TypeScript type for runtime settings listed `attachment_max_bytes` and `attachment_wait_max_s`, which aren't settings.

**Root cause:** a pattern-based edit (`sed`) meant for the assistant-info type matched the same line in the settings type too.

**Fix:** removed them; later edits were anchored to unique lines and checked with `grep` afterwards.

**Lesson:** a search-and-replace that matches more than once is a bug waiting to happen. Make the pattern unique, or review every hit.

### 14. Checks that look at real state find real problems

- The extended self-check's first run on the dev stack **failed**: the database had no admin account. It was right.
- The documentation review found that `docs/sharing.md` **promised** an AGPL source link "added in V2" that was never built, and that the backup instructions ignored the new uploads volume.

**Lesson:** an acceptance review should check the documents' promises as well as the code. A doc is a contract with its reader.

---

## The meta-lessons of V2

```mermaid
mindmap
  root((V2))
    Assume hostile input
      files lie about their type
      parsers crash
      documents give orders
    Never mix half states
      one-transaction saves
      fencing tokens
      no gap during a model switch
    Measure
      embedding batch size
      relevance threshold
      memory limit
    Test the real thing
      real ingestion in e2e
      real origin in the browser
      CSP enforced in every test
    Keep docs honest
      decisions with reasons
      acceptance cites tests
      promises get checked
```

**Next:** [Glossary →](glossary.md)
