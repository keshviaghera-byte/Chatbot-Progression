# 06 · The frontend in V2

The V1 frontend ([v1/11](../v1/11-frontend.md)) still does the chat: TanStack Query for server state, assistant-ui's ExternalStoreRuntime, the chat state machine, the SSE reader. V2 adds two big areas, **attachments and citations** for customers and the **admin pages**, plus some patterns worth learning.

---

## 6.1 Routes

```mermaid
flowchart TB
    R["/"] --> AUTH{RequireAuth}
    AUTH --> L[AppLayout: sidebar + page]
    L --> N["/ · new chat"]
    L --> C["/c/:id · a chat"]
    L --> F["/files · My files"]
    L --> AD{RequireAdmin}
    AD --> A["/admin/knowledge · /knowledge/:id · /playground<br/>/settings · /users · /usage · /gaps · /audit"]
```

[`App.tsx:41` `RequireAdmin`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/frontend/src/App.tsx#L41) only hides the pages from customers. **It isn't security**: every `/api/admin/*` call is checked by the backend (403). The sidebar shows "My files" to everyone and "Admin" to admins.

---

## 6.2 Attaching files

```mermaid
sequenceDiagram
    actor C as Customer
    participant P as ChatPage
    participant S as upload store
    participant API as Backend
    C->>P: click paperclip (first time: privacy notice → "Got it")
    C->>P: pick invoice.pdf on the new-chat screen
    P->>P: check type and size in the browser
    P->>API: POST /api/conversations {title: "invoice.pdf"}
    P->>S: startUpload(chat, file)  (XHR with progress)
    P->>P: navigate to /c/<id>, restore the typed draft
    S->>API: POST …/attachments (multipart)
    API-->>S: 202 queued
    P->>API: poll attachments every 2 s while unfinished
    C->>P: send "What's the total?" while still processing
    P->>P: hold it: "Waiting for invoice.pdf…"
    API-->>P: status indexed
    P->>API: send the held message
```

Patterns worth noticing:
- **An upload store outside React** ([`uploads.ts:21` `startUpload`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/frontend/src/features/chat/uploads.ts#L21)). Attaching on the new-chat screen creates the chat and navigates to it, which unmounts the page that started the upload. Keeping uploads in a small module-level store read with `useSyncExternalStore` lets the progress bar survive the navigation.
- **XHR, not fetch**, for uploads: `fetch` can't report upload progress ([`admin.ts:64` `uploadWithProgress`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/frontend/src/api/admin.ts#L64)). It also turns nginx's HTML "413 too large" page into the same friendly error as the backend's JSON one.
- **The held message** ([`ChatPage.tsx:80`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/frontend/src/features/chat/ChatPage.tsx#L80), [`attachmentsData.ts:33` `waitingFor`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/frontend/src/features/chat/attachmentsData.ts#L33)). The server would answer `409 attachments_processing` anyway; holding in the browser turns that into a friendly wait. The server rule stays as the backstop (decision #52).
- **The attachment bar** ([`AttachmentBar.tsx:12`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/frontend/src/features/chat/AttachmentBar.tsx#L12)) shows one chip per file: progress, "Processing…", "Processing is taking longer than usual" after the wait limit, "Ready", or the failure reason with **Retry** (only for errors a retry can fix) and **Remove**.
- **The privacy notice** shows once, before the first file picker ([`AttachmentBar.tsx:98` `AttachButton`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/frontend/src/features/chat/AttachmentBar.tsx#L98)). Remembering "Got it" is a per-browser convenience, so `localStorage` (wrapped in try/catch) is fine for it.

---

## 6.3 Citations in the reply

The model writes `[S1]`. The UI shows a small numbered chip that opens the excerpt.

```mermaid
flowchart LR
    MD["markdown text<br/>'…30 days [S2].'"] --> RP["remark plugin<br/>[S2] → link #cite-S2<br/>(text only, never code)"]
    RP --> A["a component:<br/>#cite-… → CitationChip"]
    CTX["CitationsContext<br/>(this message's citations)"] --> A
    A --> CHIP["chip '2'<br/>dimmed until the citations event"]
    CHIP -->|click| PANEL[SourcePanel]
```

- **A remark plugin** rewrites the markdown tree before rendering: `[S#]` in text nodes becomes a link to `#cite-S#`. Code nodes have no text children, so markers inside code are never touched ([`citationsData.ts:76` `markCitations`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/frontend/src/features/chat/citationsData.ts#L76)). Generic illustration of the idea (not project code):

  ```js
  // a remark plugin is a function returning a tree transformer
  const plugin = () => (tree) => visit(tree, "text", (node) => { /* split node.value, insert link nodes */ });
  ```
- **The same plugin marks the general answer.** Everything from "Not from our documents:" on gets a `data-general` attribute and renders as a labelled callout ([`citationsData.ts:105` `markGeneral`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/frontend/src/features/chat/citationsData.ts#L105)).
- **Pending chips.** The checked citations arrive in the `citations` event *after* the text, so while streaming the chips are dimmed placeholders ([`Citations.tsx:21` `CitationChip`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/frontend/src/features/chat/Citations.tsx#L21); the event is handled in [`useConversationChat.ts:138`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/frontend/src/features/chat/useConversationChat.ts#L138)).
- **Sources list** under the reply: `1 · Refund policy · p. 2 · Company document`, plus "Updated since", "Removed" or "File deleted" when the source has changed.

### The source panel: accessibility done properly

[`Citations.tsx:100` `SourcePanel`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/frontend/src/features/chat/Citations.tsx#L100) is a right-hand drawer on desktop and a bottom sheet on mobile (the same component, different CSS). It behaves like a proper dialog:
- `role="dialog"` with `aria-modal`, and a title the screen reader announces,
- focus moves into it, **Tab is trapped** inside it, and **Esc** closes it,
- focus **returns to the chip** that opened it,
- **← / →** move between sources,
- chips are labelled for screen readers ("Source 1, Refund policy, page 2").

---

## 6.4 The admin pages

| Page | Notable technique |
|---|---|
| Knowledge base ([`KnowledgePage.tsx:23`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/frontend/src/features/admin/KnowledgePage.tsx#L23)) | Polls every 3 s while any document is unfinished (TanStack Query `refetchInterval` as a function of the data) |
| Document detail | Extracted text and chunks, paginated: exactly what the bot reads |
| Search playground | Calls the search without any AI call, showing score and "would be used / doesn't fit / below the minimum" |
| Settings ([`SettingsPage.tsx:24`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/frontend/src/features/admin/SettingsPage.tsx#L24)) | Each draft is sent to `/settings/preview`; the **budget bar** ([`SettingsPage.tsx:226` `BudgetBar`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/frontend/src/features/admin/SettingsPage.tsx#L226)) and field errors update live; Save stays disabled while there are problems; a version conflict reloads the other admin's version |
| Users | Search, role change, disable; env admins and the last admin can't be changed |
| Usage ([`UsageDashboard.tsx:81` `DailyChart`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/frontend/src/features/admin/UsageDashboard.tsx#L81)) | Stat tiles, a single-series column chart with tooltips and a table view, per-user and per-model tables |
| Knowledge gaps, Audit log | Lists with status tabs and filters, "load more" pagination |
| Embeddings tab ([`EmbeddingsTab.tsx:10`](https://github.com/keshviaghera-byte/Chatbot-Progression/blob/v2.0/frontend/src/features/admin/EmbeddingsTab.tsx#L10)) | Polls a running switch every 2 s and shows progress, failures, retry and cancel |

**Charts follow simple rules:** one series means one colour and no legend (the title names it); thin bars with a 2 px gap; a quiet grid; a table view for exact numbers and screen readers. The colours are CSS variables with light and dark values.

---

## 6.5 Patterns the linter taught

The React lint rules (oxlint, with the React Compiler's checks) caught real design issues during V2:
- **Don't copy server data into state with an effect.** The settings page first did `useEffect(() => setDraft(saved))`. The fix *derives* it instead: `const draft = edits ?? saved`. One source of truth, and no extra render.
- **No impure calls during render.** `new Date()` inside render gives a different "now" each time; the usage page takes "now" once, with `useState(() => Date.now())`.
- **Files export components *or* helpers, not both**, so fast refresh works. That's why there are pairs like `AttachmentBar.tsx` and `attachmentsData.ts`, or `Citations.tsx` and `citationsData.ts`.

## 6.6 Exercises

1. Attach a file on the new-chat screen while you have typed text. Trace in `ChatPage.tsx` how the draft survives the navigation.
2. Open a source panel and press Tab repeatedly. Find the code that keeps focus inside, and the line that returns focus to the chip.
3. In the settings page, why is the draft derived (`edits ?? saved`) instead of copied into state? What bug does copying invite when someone else saves?
4. Why can't a `fetch` upload show a progress bar? Read `uploadWithProgress` and find the event that makes it possible.

**Next:** [07 · Docker-first workflow and testing →](07-docker-and-testing.md)
