import { expect, test, type Page } from "./fixtures";

// V3.5: every RAG technique is switched in Admin -> RAG pipeline, with its effect and cost explained.

const ADMIN = { email: "admin@example.com", password: "e2e-admin-password-1" };
const shots = (name: string) => `e2e/screenshots/${name}.png`;

async function login(page: Page) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(ADMIN.email);
  await page.getByLabel("Password").fill(ADMIN.password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByLabel("Message")).toBeVisible();
}

test("admin sees every technique with its cost and measured effect, switches some, saves and sees the audit", async ({ page }) => {
  await login(page);
  await page.goto("/admin/rag");
  await expect(page.getByRole("heading", { name: "RAG pipeline" })).toBeVisible();
  for (const key of ["query_rewrite", "hybrid", "rerank", "threshold", "keyword_rescue", "mmr", "compression", "budget"]) {
    await expect(page.getByTestId(`technique-${key}`)).toBeVisible();
  }
  const rerank = page.getByTestId("technique-rerank");
  await expect(rerank).toContainText("Cost: +0.5 s per question, no tokens");
  await expect(rerank.getByRole("table")).toContainText("0.830");
  await page.screenshot({ path: shots("40-admin-rag-pipeline"), fullPage: true });

  // Switch on query rewriting and keyword rescue; the cards show unsaved changes and the cost line updates.
  await page.getByRole("switch", { name: "Use Query rewriting (LLM)" }).click();
  await page.getByRole("switch", { name: "Use Keyword rescue for exact lookups" }).click();
  await expect(page.getByTestId("technique-query_rewrite")).toContainText("Unsaved change");
  await expect(page.getByLabel("Cost of this configuration")).toContainText("rewriting on follow-ups");
  await expect(page.getByLabel("Keyword top N that always passes")).toHaveValue("3");

  // Vector search makes keyword rescue invalid: the server check blocks the save.
  await page.getByRole("switch", { name: "Use Hybrid search (vector + keyword)" }).click();
  await expect(page.getByText("Keyword rescue needs hybrid search")).toBeVisible();
  await expect(page.getByRole("button", { name: "Save pipeline" })).toBeDisabled();
  await page.getByRole("switch", { name: "Use Hybrid search (vector + keyword)" }).click();

  await page.getByRole("button", { name: "Save pipeline" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Saved." })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("switch", { name: "Use Query rewriting (LLM)" })).toHaveAttribute("aria-checked", "true");

  await page.goto("/admin/audit");
  await expect(page.getByTestId("audit-list")).toContainText("query_rewrite_enabled");

  // Back to the V3 default with the preset, so other specs see the usual pipeline.
  await page.goto("/admin/rag");
  await page.getByRole("button", { name: "V3 default (hybrid + reranker)" }).click();
  await page.getByRole("button", { name: "Save pipeline" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Saved." })).toBeVisible();
});
