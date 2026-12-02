import { expect, test, type Page } from "./fixtures";

// The e2e stack seeds one admin with the CLI (docker-compose.e2e.yml `seed`). The API runs real
// ingestion (sandboxed extraction + the baked-in fastembed model) and the fake LLM provider.

const ADMIN = { email: "admin@example.com", password: "e2e-admin-password-1" };
const shots = (name: string) => `e2e/screenshots/${name}.png`;
const unique = (tag: string) => `${tag}-${Date.now()}-${Math.floor(Math.random() * 1e6)}`;

async function login(page: Page, email: string, password: string) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByLabel("Message")).toBeVisible();
}

const POLICY = `Returns policy

Customers may return any lamp within 30 days of delivery for a full refund.
Damaged items are replaced free of charge; send a photo to the support team first.
Refunds reach the original payment method within 5 business days.
`;

test("admin uploads a document, previews it, finds it in the playground, and sees it audited", async ({ page }) => {
  await login(page, ADMIN.email, ADMIN.password);
  await page.getByRole("link", { name: "Admin" }).click();
  await expect(page).toHaveURL(/\/admin\/knowledge$/);

  const name = `${unique("returns")}.txt`;
  await page.getByTestId("kb-upload-input").setInputFiles({ name, mimeType: "text/plain", buffer: Buffer.from(POLICY) });
  const row = page.getByTestId("kb-row").filter({ hasText: name.replace(/\.txt$/, "") });
  await expect(row).toBeVisible();
  // Real extraction + embedding; the page polls until it is ready.
  await expect(row.getByText("Ready")).toBeVisible({ timeout: 60_000 });
  await page.screenshot({ path: shots("20-admin-knowledge"), fullPage: true });

  await row.getByRole("link").first().click();
  await expect(page.getByTestId("document-preview")).toContainText("full refund");
  await page.getByRole("tab", { name: "Chunks" }).click();
  await expect(page.getByTestId("document-preview")).toContainText("tokens");

  await page.getByRole("link", { name: "Search playground" }).click();
  await page.getByLabel("Question").fill("How long do refunds take?");
  await page.getByRole("button", { name: "Search" }).click();
  const results = page.getByTestId("playground-results");
  await expect(results).toContainText("5 business days");
  await expect(results).toContainText("Would be used");
  await page.screenshot({ path: shots("21-admin-playground"), fullPage: true });

  await page.getByRole("link", { name: "Audit log" }).click();
  await expect(page.getByTestId("audit-list")).toContainText("document.upload");
});

test("admin changes settings: live budget check, save, conflict-free reload, audit entry", async ({ page }) => {
  await login(page, ADMIN.email, ADMIN.password);
  await page.goto("/admin/settings");
  const business = page.getByLabel("Business name");
  const newName = unique("Acme Lamps");
  await business.fill(newName);

  // A budget that can't fit is flagged before saving, and Save is blocked.
  await page.getByRole("tab", { name: "Token budget & retrieval" }).click();
  const budget = page.getByLabel("Context budget (tokens per request)");
  const original = await budget.inputValue();
  await budget.fill("600");
  await expect(page.getByText("Fix the highlighted fields before saving.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Save settings" })).toBeDisabled();
  await page.screenshot({ path: shots("22-admin-settings-invalid"), fullPage: true });
  await budget.fill(original);
  await expect(page.getByText("Fix the highlighted fields before saving.")).toBeHidden();

  await page.getByRole("button", { name: "Save settings" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Saved." })).toBeVisible();
  await page.reload();
  await expect(page.getByLabel("Business name")).toHaveValue(newName);

  await page.goto("/admin/audit");
  await expect(page.getByTestId("audit-list")).toContainText("settings.update");
  await expect(page.getByTestId("audit-list")).toContainText("business_name");

  // Embeddings tab: the real bundled model is active; only one is bundled, so no switch is offered.
  await page.goto("/admin/settings");
  await page.getByRole("tab", { name: "Embeddings" }).click();
  const tab = page.getByTestId("embeddings-tab");
  await expect(tab).toContainText("BAAI/bge-small-en-v1.5");
  await expect(tab).toContainText("No other embedding model is bundled");
  await expect(page.getByRole("button", { name: "Save settings" })).toBeHidden();
});

test("admin sees users and usage; customers can't open the admin area", async ({ page, browser }) => {
  // A customer with some usage.
  const customerEmail = `${unique("cust")}@example.com`;
  const ctx = await browser.newContext();
  const customer = await ctx.newPage();
  await customer.goto("/register");
  await customer.getByLabel("Email").fill(customerEmail);
  await customer.getByLabel("Password").fill("e2e-password-1");
  await customer.getByRole("button", { name: "Create account" }).click();
  await customer.getByLabel("Message").fill("Hello there");
  await customer.getByLabel("Message").press("Enter");
  await expect(customer.getByTestId("assistant-message").last()).toContainText("(fake reply)");

  // No admin link, and /admin redirects home; the API refuses with 403.
  await expect(customer.getByRole("link", { name: "Admin" })).toHaveCount(0);
  await customer.goto("/admin/settings");
  await expect(customer).not.toHaveURL(/\/admin/);
  const resp = await customer.request.get("/api/admin/settings");
  expect(resp.status()).toBe(403);

  await login(page, ADMIN.email, ADMIN.password);
  await page.goto("/admin/users");
  await page.getByLabel("Search by email").fill(customerEmail);
  await page.getByRole("button", { name: "Search" }).click();
  const row = page.getByTestId("user-row").filter({ hasText: customerEmail });
  await expect(row).toContainText("Customer");

  // Disabling cuts the customer's existing session off immediately; enabling restores access.
  page.once("dialog", (d) => d.accept());
  await row.getByRole("button", { name: "Disable" }).click();
  await expect(row).toContainText("Disabled");
  expect((await customer.request.get("/api/conversations")).status()).toBe(401);
  await row.getByRole("button", { name: "Enable" }).click();
  await expect(row).toContainText("Active");
  await ctx.close();

  await page.goto("/admin/usage");
  await expect(page.getByTestId("usage-tiles")).toContainText("Total tokens");
  await expect(page.getByTestId("usage-by-user")).toContainText(customerEmail);
  await page.screenshot({ path: shots("23-admin-usage"), fullPage: true });

  // V6: Operations shows latency percentiles, the route table and the cost estimate (numbers only).
  await page.getByRole("link", { name: "Operations" }).click();
  await expect(page.getByTestId("ops-tiles")).toContainText("First token (chat)");
  await expect(page.getByTestId("ops-tasks")).toContainText("Chat replies");
  await expect(page.getByTestId("ops-http")).toContainText("/api/conversations/{conversation_id}/messages");
  await expect(page.getByTestId("ops-models")).toContainText("checked 2026-12-02");
  await expect(page.locator("body")).not.toContainText(customerEmail);
  await page.screenshot({ path: shots("40-admin-operations"), fullPage: true });
});
