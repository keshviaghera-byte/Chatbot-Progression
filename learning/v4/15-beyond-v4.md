# 15 · Beyond V4: tool use in the real world

V4 is deliberately small: five internal tools, a three-step loop, one human approval. This chapter is
the map of what's out there, and when each piece becomes worth it.

---

## 1. Agent frameworks

Libraries like LangGraph, the OpenAI Agents SDK, AutoGen, CrewAI and others give you:
- graphs of steps;
- persisted state;
- branching and retries;
- several cooperating agents;
- human-in-the-loop pauses that can last days.

**When they earn their place:** workflows that branch, pause and resume (a refund that waits for a
warehouse check), or hand off between agents or to humans.

**When they don't:** a bounded loop of a few steps, like ours (decision #72). The framework's
abstractions then cost more to understand and debug than they save. Many production systems start with
a plain loop for exactly this reason.

## 2. MCP (Model Context Protocol)

An open protocol for exposing tools and data to LLM applications in a standard way. An "MCP server"
offers tools, resources and prompts; any MCP-capable client (desktop assistants, IDEs, your own app)
can use them.
- **Useful when** tools must be shared across many apps or teams, or provided by third parties.
- **For us:** our tools are internal Python functions, so MCP would add a process boundary without a
  benefit. Worth knowing; adopt it when tools need to live outside the app.
- **Security caution:** an MCP server's tool *descriptions* are text the model reads. A malicious server
  can inject instructions through them. Treat third-party tool descriptions as untrusted, like
  documents.

## 3. Structured outputs and JSON mode

Many providers can **constrain** generation to a JSON schema ("structured outputs", "strict" function
calling). The model then can't produce invalid JSON or unknown fields.
- **It helps:** fewer `invalid_args`.
- **It doesn't replace validation:** valid shape ≠ valid meaning (an order number that isn't yours is
  perfectly valid JSON). Keep the backend checks.
- Groq supports JSON mode and JSON schema on some models (`docs/providers.md`). Our first real run had 0
  invalid calls, so we didn't need it yet.

## 4. Many tools: selecting which to offer

Five tools cost about 1,045 tokens per step. Fifty would cost about 10,000. Approaches:
- **Per-context tool sets:** only order tools on the "orders" page, for example. Our admin switches are
  a static version of this.
- **Tool retrieval:** embed the tool descriptions and offer only the top-k matches for the message (RAG
  over tools). V2's embedding code could do it.
- **Routing:** a small, cheap model or classifier picks a category first.
- **Hierarchies:** one "orders" tool with a sub-command, instead of ten tools.

Evaluate selection accuracy before and after. Hiding the right tool is a new failure mode.

## 5. Real integrations

Replacing demo data with real systems (an order API, a CRM, a helpdesk) brings:
- **Authentication per user:** OAuth 2.0, so the tool acts *as the customer* with scoped tokens, not as
  an all-powerful service account. Store tokens encrypted; refresh them; revoke them on logout.
- **Least privilege:** read-only credentials for read tools; separate keys per tool.
- **Network failures:** timeouts (we have them), retries with backoff for *reads only*, and circuit
  breakers so a dead dependency doesn't stall every reply.
- **Idempotency keys** on every write to the external API: our action id is the natural key.
- **Webhooks:** the external system tells you when something changed (a ticket answered), instead of the
  model polling.
- **Rate limits** of the external API, on top of the LLM's.

## 6. Multi-step side effects: sagas

What if confirming an action means two writes in two systems ("create the return label, then refund")
and the second fails? You can't roll back an external API with a database transaction. The pattern is a
**saga**:
- each step has a **compensating action** (cancel the label);
- a coordinator runs the steps and compensates in reverse on failure.

Keep the human confirmation *before* the saga starts, and record every step, like our `tool_calls`.

## 7. Approval patterns

| Pattern | Example | Note |
|---|---|---|
| User confirms (ours) | "Create this ticket?" | Fine when the user is the one affected |
| Staff approves | An agent proposes a refund; a manager approves | Add an `approved_by` and a role check; same status machine |
| Policy auto-approves | Refunds under ₹500 auto-approved | Code decides, not the model; log the rule used |
| Two-person rule | Large payouts | Two different approvers |
| Dry run | Show the exact change before doing it | Our card's summary is a small dry run |

## 8. Guardrails and monitoring

- **Input and output classifiers:** detect injection attempts or policy violations before or after the
  model. They reduce the chance; they don't replace consequence-based design (chapter 08).
- **Tool-call policies:** rules outside the model ("never more than 1 ticket per customer per hour").
- **Tracing:** OpenTelemetry-style traces of each step (model call, tool call, latency, tokens). We log
  a `tools` trace per turn; a tracing backend would make it browsable.
- **Production evaluation:** sample real conversations (with consent and masking), label them, and add
  them to the test set. The best test cases come from real failures.
- **Alerts:** a spike in `invalid_args`, `timeout` or unrequested actions usually means a model or prompt
  change went wrong.

## 9. Model choice for tools

- Models differ a lot in tool use: parallel calls, argument quality, resistance to injection, verbosity
  of notes. Our probe saw this between qwen and gpt-oss.
- **Re-run the probe and the tool evaluation whenever the model changes.** Providers update models
  behind the same name.
- A bigger model isn't always better for tools. Measure selection accuracy and cost together.

## 10. Where this project goes next

- **V5 (roadmap):** memory and personalisation. Note the overlap: stored preferences are another place
  where injected text can persist. Apply chapter 08 to memory too.
- **V4 follow-ups recorded in the decisions:**
  - re-measure after the document fix;
  - per-step usage;
  - a read-only database role for read tools;
  - evaluating a second model.

---

**Final self-test:** for any new tool idea, answer these six questions before writing code:
1. What's its worst effect if the model is fooled? (Read, draft or action.)
2. Where does "who is asking" come from?
3. What must the input refuse?
4. What does the customer see, and what must they never see?
5. How will you know it works: which evaluation cases?
6. What does it cost per request, and is it worth it?
