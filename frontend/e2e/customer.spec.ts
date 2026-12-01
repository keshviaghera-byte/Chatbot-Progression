import { request as apiRequest } from "@playwright/test";
import { expect, test, type Page } from "./fixtures";

// Customer-side V2 flows (docs/v2-architecture.md §12) against the real ingestion pipeline and the
// fake LLM provider. Fake markers: [fake:cite] cites S1, [fake:cite_all] cites every source,
// [fake:general] answers with a labelled general part.

const ADMIN = { email: "admin@example.com", password: "e2e-admin-password-1" };
const shots = (name: string) => `e2e/screenshots/${name}.png`;
const unique = (tag: string) => `${tag}-${Date.now()}-${Math.floor(Math.random() * 1e6)}`;

const INVOICE = "Invoice 4471\nCustomer: Priya\nAmount: 4500 rupees\nDue date: 1 December 2026\n";
const REFUNDS = `Refund policy

Refunds reach the original payment method within 5 business days after we receive the returned item.
Customers may return any lamp within 30 days of delivery for a full refund.
`;

async function register(page: Page) {
  await page.goto("/register");
  await page.getByLabel("Email").fill(`${unique("cust")}@example.com`);
  await page.getByLabel("Password").fill("e2e-password-1");
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: "How can we help?" })).toBeVisible();
}

/** Attach a file through the paperclip; the privacy notice appears the first time in this browser. */
async function attach(page: Page, name: string, body: string) {
  const chooser = page.waitForEvent("filechooser");
  await page.getByRole("button", { name: "Attach a file" }).click();
  const gotIt = page.getByRole("button", { name: "Got it" });
  if (await gotIt.isVisible().catch(() => false)) await gotIt.click();
  await (await chooser).setFiles({ name, mimeType: "text/plain", buffer: Buffer.from(body) });
}

async function send(page: Page, text: string) {
  await expect(page.getByRole("button", { name: "Stop" })).toBeHidden();
  await page.getByLabel("Message").fill(text);
  await page.getByLabel("Message").press("Enter");
}

const lastReply = (page: Page) => page.getByTestId("assistant-message").last();

/** A company document, uploaded and indexed through the admin API (as the admin UI does). */
async function ensureCompanyDocument(baseURL: string) {
  const api = await apiRequest.newContext({ baseURL, extraHTTPHeaders: { Origin: baseURL } });
  expect((await api.post("/api/auth/login", { data: ADMIN })).ok()).toBeTruthy();
  const existing = await (await api.get("/api/admin/documents?q=Refund%20policy%20e2e")).json();
  let id: string = existing.items[0]?.id;
  if (!id) {
    const resp = await api.post("/api/admin/documents", {
      multipart: { file: { name: "refund-policy-e2e.txt", mimeType: "text/plain", buffer: Buffer.from(REFUNDS) } },
    });
    expect(resp.status()).toBe(202);
    id = (await resp.json()).id;
  }
  await expect
    .poll(async () => (await (await api.get(`/api/admin/documents/${id}`)).json()).status, { timeout: 60_000 })
    .toBe("indexed");
  await api.dispose();
}

test("attach on the new-chat screen: chat is created, the first message waits for the file, the answer cites it", async ({
  page,
}) => {
  await register(page);
  await page.getByLabel("Message").fill("draft kept");
  await attach(page, "invoice-4471.txt", INVOICE);

  // The chat exists right away, named after the file; the typed draft survives the navigation.
  await expect(page).toHaveURL(/\/c\/[0-9a-f-]{36}$/);
  await expect(page.getByTestId("conversation-title")).toHaveText("invoice-4471.txt");
  await expect(page.getByLabel("Message")).toHaveValue("draft kept");
  await expect(page.getByTestId("attachment-bar")).toContainText("invoice-4471.txt");

  // Sent immediately: held until the file is ready, so the reply can use it.
  await send(page, "[fake:cite] What amount is on my invoice?");
  await expect(lastReply(page)).toContainText("(fake reply)", { timeout: 60_000 });
  await expect(page.getByTestId("attachment-chip")).toContainText("Ready");
  const sources = lastReply(page).getByTestId("sources-list");
  await expect(sources).toContainText("invoice-4471.txt");
  await expect(sources).toContainText("Your file");
  await expect(page.getByTestId("conversation-title")).toContainText("What amount is on my invoice?");
  await page.screenshot({ path: shots("30-customer-cited-answer"), fullPage: true });

  // Source panel: opens from the chip, shows the excerpt, Esc closes it and focus returns to the chip.
  const chip = lastReply(page).getByTestId("citation-chip").first();
  await expect(chip).toHaveAttribute("aria-label", /^Source 1, invoice-4471\.txt/);
  await chip.click();
  const panel = page.getByTestId("source-panel");
  await expect(panel).toBeVisible();
  await expect(panel.getByTestId("source-excerpt")).toContainText("4500 rupees");
  await expect(panel.getByRole("button", { name: "Close source" })).toBeFocused();
  await page.screenshot({ path: shots("31-customer-source-panel") });
  await page.keyboard.press("Escape");
  await expect(panel).toBeHidden();
  await expect(chip).toBeFocused();
});

test("company and customer sources together: list, panel badges, ← → navigation, no download", async ({ page, baseURL }) => {
  await ensureCompanyDocument(baseURL!);
  await register(page);
  await attach(page, "invoice-4471.txt", INVOICE);
  await expect(page.getByTestId("attachment-chip")).toContainText("Ready", { timeout: 60_000 });

  await send(page, "[fake:cite_all] How long do refunds take for my invoice?");
  await expect(lastReply(page)).toContainText("(fake reply)");
  const sources = lastReply(page).getByTestId("sources-list");
  await expect(sources).toContainText("Your file");
  await expect(sources).toContainText("Refund policy e2e"); // titles are made readable from the file name
  await expect(sources).toContainText("Company document");

  await sources.getByRole("button").first().click();
  const panel = page.getByTestId("source-panel");
  await expect(panel).toContainText("Source 1 of");
  await page.keyboard.press("ArrowRight");
  await expect(panel).toContainText("Source 2 of");
  // Company documents are never downloadable or openable by customers (D2).
  await expect(panel.getByRole("link")).toHaveCount(0);
  await page.keyboard.press("ArrowLeft");
  await expect(panel).toContainText("Source 1 of");
  await page.keyboard.press("Escape");
});

test("general answers are a labelled callout; markdown can't load images or run script links", async ({ page }) => {
  await register(page);
  await send(page, "[fake:general] Can you recommend a lamp for reading?");
  const callout = lastReply(page).getByTestId("general-answer");
  await expect(callout).toContainText("General information, not from our documents");
  await expect(callout).toContainText("some general information.");
  await expect(lastReply(page)).toContainText("I couldn't find this in our documents.");

  // The fake provider echoes the message, so the reply contains this markdown.
  await send(page, "![pixel](https://example.com/p.png) [bad](javascript:alert(1)) [site](https://example.com/help)");
  const reply = lastReply(page);
  await expect(reply).toContainText("[image: pixel]");
  await expect(reply.locator("img")).toHaveCount(0);
  await expect(reply.locator('a[href^="javascript"]')).toHaveCount(0);
  const link = reply.getByRole("link", { name: "site" });
  await expect(link).toHaveAttribute("target", "_blank");
  await expect(link).toHaveAttribute("rel", /noopener/);
  await expect(reply).toContainText("(https://example.com/help)"); // the real address is visible
  await page.screenshot({ path: shots("32-customer-general-and-markdown"), fullPage: true });
});

test("a question sent while an attached file is still creating the chat goes to that chat and waits for the file", async ({ page }) => {
  // Regression: the message created a second chat and the page then moved to the file's chat, so the
  // question was lost (flaky "My files" / "bottom sheet" tests). Delay chat creation to hit it every time.
  await register(page);
  await page.route("**/api/conversations", async (route) => {
    if (route.request().method() === "POST") await new Promise((r) => setTimeout(r, 1500));
    await route.continue();
  });
  await attach(page, "invoice-4471.txt", INVOICE);
  await page.getByLabel("Message").fill("[fake:cite] What is the due date?");
  await page.getByLabel("Message").press("Enter");

  await expect(page).toHaveURL(/\/c\/[0-9a-f-]{36}$/);
  await expect(lastReply(page)).toContainText("(fake reply)", { timeout: 60_000 });
  await expect(lastReply(page).getByTestId("sources-list")).toContainText("invoice-4471.txt");
  await expect(page.getByTestId("attachment-bar")).toContainText("invoice-4471.txt");
  await page.unroute("**/api/conversations");
  // Exactly one chat was created.
  const list = await page.request.get("/api/conversations");
  expect(await list.json()).toHaveLength(1);
});

test("text typed while an attached file is creating the chat is still in the box on that chat", async ({ page }) => {
  // Regression: the draft was captured when the navigation started, but React Router keeps the old screen
  // usable until the new one renders; text typed in between was lost. It is now handed over at unmount.
  await register(page);
  let release: () => void = () => {};
  const released = new Promise<void>((r) => (release = r));
  await page.route("**/api/conversations", async (route) => {
    if (route.request().method() === "POST") await released;
    await route.continue();
  });
  await attach(page, "invoice-4471.txt", INVOICE);
  await page.getByLabel("Message").fill("A draft I am still writing");
  release();
  await expect(page).toHaveURL(/\/c\/[0-9a-f-]{36}$/);
  await expect(page.getByLabel("Message")).toHaveValue("A draft I am still writing");
  await page.unroute("**/api/conversations");
  await expect(page.getByTestId("assistant-message")).toHaveCount(0); // a draft, not sent
});

test("a question sent while a just-opened chat is still loading is held, not lost", async ({ page }) => {
  // Regression: Enter on a chat page that hadn't loaded its messages yet emptied the box and sent nothing.
  await register(page);
  await page.route("**/api/conversations/*/messages", async (route) => {
    if (route.request().method() === "GET") await new Promise((r) => setTimeout(r, 1500));
    await route.continue();
  });
  // Typed first, so it arrives on the chat page as the restored draft; Enter while that page still loads.
  await page.getByLabel("Message").fill("[fake:cite] What is the due date?");
  await attach(page, "invoice-4471.txt", INVOICE);
  await expect(page).toHaveURL(/\/c\/[0-9a-f-]{36}$/);
  await expect(page.getByLabel("Message")).toHaveValue("[fake:cite] What is the due date?");
  await page.getByLabel("Message").press("Enter");
  await expect(lastReply(page)).toContainText("(fake reply)", { timeout: 60_000 });
  await expect(lastReply(page).getByTestId("sources-list")).toContainText("invoice-4471.txt");
  await page.unroute("**/api/conversations/*/messages");
});

test("My files lists attachments; deleting one keeps past answers and marks the source as deleted", async ({ page }) => {
  await register(page);
  await attach(page, "invoice-4471.txt", INVOICE);
  await send(page, "[fake:cite] What is the due date?");
  await expect(lastReply(page).getByTestId("sources-list")).toContainText("invoice-4471.txt", { timeout: 60_000 });
  const chatUrl = page.url();

  await page.getByRole("link", { name: "My files" }).click();
  const row = page.getByTestId("my-file-row").filter({ hasText: "invoice-4471.txt" });
  await expect(row).toContainText("Ready");
  await expect(row).toContainText("What is the due date?"); // the chat it belongs to
  page.once("dialog", (d) => d.accept());
  await row.getByRole("button", { name: "Delete invoice-4471.txt" }).click();
  await expect(row).toHaveCount(0);

  await page.goto(chatUrl);
  await expect(lastReply(page)).toContainText("(fake reply)");
  await expect(lastReply(page).getByTestId("sources-list")).toContainText("File deleted");
  await expect(page.getByTestId("attachment-bar")).toHaveCount(0);
});

test("files the server can't use are explained; wrong types are refused in the browser", async ({ page }) => {
  await register(page);
  const chooser = page.waitForEvent("filechooser");
  await page.getByRole("button", { name: "Attach a file" }).click();
  const gotIt = page.getByRole("button", { name: "Got it" });
  await expect(gotIt).toBeVisible(); // privacy notice before the first attachment
  await gotIt.click();
  await (await chooser).setFiles({ name: "photo.png", mimeType: "image/png", buffer: Buffer.from("not really") });
  await expect(page.getByTestId("send-notice")).toContainText("only PDF, TXT and Markdown files");
  await expect(page).not.toHaveURL(/\/c\//); // nothing was created
});

test("mobile: the source panel is a bottom sheet", async ({ browser }) => {
  const ctx = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
  const page = await ctx.newPage();
  await register(page);
  await attach(page, "invoice-4471.txt", INVOICE);
  await send(page, "[fake:cite] What amount is on my invoice?");
  await lastReply(page).getByTestId("citation-chip").first().click({ timeout: 60_000 });
  const panel = page.getByTestId("source-panel");
  await expect(panel).toBeVisible();
  const box = (await panel.boundingBox())!;
  expect(Math.round(box.y + box.height)).toBe(844); // anchored to the bottom
  expect(Math.round(box.width)).toBe(390); // full width
  await page.screenshot({ path: shots("33-mobile-source-sheet") });
  await ctx.close();
});

test("the chat footer links to the source code (AGPL-3.0)", async ({ page }) => {
  await register(page);
  const link = page.getByRole("link", { name: "Source code (AGPL-3.0)" });
  await expect(link).toHaveAttribute("href", "https://example.com/source");
  await expect(link).toHaveAttribute("target", "_blank");
});

test("every page is served with the Content-Security-Policy", async ({ page }) => {
  const resp = await page.goto("/login");
  const csp = resp!.headers()["content-security-policy"];
  expect(csp).toContain("default-src 'self'");
  expect(csp).toContain("img-src 'self' data:");
  expect(csp).toContain("frame-ancestors 'none'");
});
