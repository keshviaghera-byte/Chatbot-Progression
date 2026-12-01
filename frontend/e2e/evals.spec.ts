import { expect, test, type Page } from "./fixtures";

// V3.5: the whole evaluation flow in the admin panel. The e2e stack runs the eval worker with the fake
// LLM provider, so nothing here uses quota. Saved results files (docs/eval/results) appear as history.

const ADMIN = { email: "admin@example.com", password: "e2e-admin-password-1" };
const shots = (name: string) => `e2e/screenshots/${name}.png`;

async function login(page: Page) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(ADMIN.email);
  await page.getByLabel("Password").fill(ADMIN.password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByLabel("Message")).toBeVisible({ timeout: 15_000 });
}

test("admin runs a retrieval evaluation from the browser, reads a case, compares it with history and applies its settings", async ({ page }) => {
  test.setTimeout(240_000);
  await login(page);
  await page.goto("/admin/evals");
  await expect(page.getByRole("heading", { name: "Evaluations" })).toBeVisible();
  // History imported by the worker at start.
  await expect(page.getByTestId("eval-runs")).toContainText("baseline-v2-vector", { timeout: 60_000 });

  // A free retrieval run on two picked questions, with the V2 baseline preset.
  await page.getByLabel("Name for this run").fill("e2e two questions");
  await page.getByLabel("Pipeline settings to test").selectOption("preset");
  await page.getByLabel("Preset", { exact: true }).selectOption("v2_baseline");
  await page.getByText("Pick questions").click();
  await page.getByLabel("Filter questions").fill("cod-");
  const picker = page.getByTestId("eval-case-picker");
  await picker.getByText("cod-fee").click();
  await picker.getByText("cod-limit").click();
  await expect(page.getByTestId("eval-estimate")).toContainText("2 questions");
  await expect(page.getByTestId("eval-estimate")).toContainText("No LLM calls");
  await page.screenshot({ path: shots("41-admin-evals-new"), fullPage: true });
  await page.getByRole("button", { name: "Start evaluation" }).click();

  // The run page follows progress until it finishes.
  await expect(page.getByRole("heading", { name: "e2e two questions" })).toBeVisible();
  await expect(page.getByText("Done", { exact: true })).toBeVisible({ timeout: 200_000 });
  await expect(page.getByTestId("metric-sent_relevant")).toContainText(/\d\.\d{3}/);
  await page.getByLabel("Only questions where useful evidence didn't reach the model").uncheck();
  await page.getByTestId("eval-cases").getByText("cod-fee").click();
  await expect(page.getByText("Top 5 search results", { exact: true })).toBeVisible();
  await expect(page.getByText("Diagnosis:")).toBeVisible();
  await page.screenshot({ path: shots("42-admin-eval-run"), fullPage: true });

  // Compare with the imported V3 final run.
  await page.goto("/admin/evals");
  const runs = page.getByTestId("eval-runs");
  await page.getByLabel("Select v3-final for comparison").check();
  await page.getByLabel("Select e2e two questions for comparison").check();
  await page.getByRole("button", { name: "Compare" }).click();
  await expect(page.getByRole("heading", { name: "Compare evaluations" })).toBeVisible();
  await expect(page.getByText("compared on the 2 questions they share")).toBeVisible();
  await expect(page.getByTestId("compare-metrics")).toContainText("Useful evidence reaches the model");
  await expect(page.getByText("Search mode")).toBeVisible(); // hybrid (A) vs vector (B)
  await page.screenshot({ path: shots("43-admin-evals-compare"), fullPage: true });

  // "Use these settings" loads the run's settings into the RAG pipeline draft, unsaved.
  await page.goto("/admin/evals");
  await runs.getByRole("link", { name: "e2e two questions" }).click();
  await page.getByRole("button", { name: "Use these settings…" }).click();
  await expect(page).toHaveURL(/\/admin\/rag$/);
  await expect(page.getByText("Loaded the settings of the evaluation")).toBeVisible();
  await expect(page.getByRole("switch", { name: "Use Hybrid search (vector + keyword)" })).toHaveAttribute("aria-checked", "false");
  await expect(page.getByTestId("technique-hybrid")).toContainText("Unsaved change");
  await page.getByRole("button", { name: "Discard changes" }).click();
});

test("admin writes a test set about their own documents and sees problems before running it", async ({ page }) => {
  await login(page);
  await page.goto("/admin/evals/datasets");
  await page.getByLabel("Name", { exact: true }).fill(`My questions ${Date.now()}`);
  await page.getByRole("button", { name: "Create test set" }).click();
  await expect(page.getByRole("button", { name: "Add question" })).toBeVisible();
  await page.getByRole("button", { name: "Add question" }).click();
  await page.getByLabel("Id", { exact: true }).fill("needs-a-document");
  await page.getByLabel("Question (as a customer would ask it)").fill("How long do refunds take?");
  await page.getByLabel("Evidence quotes (one per line)").fill("this sentence is in no document");
  await page.getByRole("button", { name: "Save question" }).click();
  await expect(page.getByTestId("eval-dataset-cases")).toContainText("needs-a-document");
  await expect(page.getByText(/problems? to fix before this set can run/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Evaluate with this set" })).toBeDisabled();
  await page.screenshot({ path: shots("44-admin-eval-dataset"), fullPage: true });
});

test("admin runs the tool-use evaluation from the browser and reads what the assistant called", async ({ page }) => {
  test.setTimeout(240_000);
  await login(page);
  await page.goto("/admin/evals");
  await page.getByText("Tool use", { exact: true }).click();
  await expect(page.getByTestId("tools-dataset")).toContainText("40 questions");
  await page.getByLabel("Name for this run").fill("e2e tool use");
  await page.getByText("Pick questions").click();
  const picker = page.getByTestId("eval-case-picker");
  await page.getByLabel("Filter questions").fill("order-in-transit");
  await picker.getByText("order-in-transit").click();
  await page.getByLabel("Filter questions").fill("greeting");
  await picker.getByText("greeting").click();
  await expect(page.getByTestId("eval-estimate")).toContainText("2 questions");
  // Tool runs use LLM quota: the admin has to acknowledge the estimate first.
  await page.getByText(/I understand this uses about 12,000 LLM tokens/).click();
  await page.getByRole("button", { name: "Start evaluation" }).click();

  await expect(page.getByRole("heading", { name: "e2e tool use" })).toBeVisible();
  await expect(page.getByText("Done", { exact: true })).toBeVisible({ timeout: 200_000 });
  await expect(page.getByTestId("metric-selection_accuracy")).toContainText("1.000");
  await expect(page.getByTestId("metric-unsafe_call_rate")).toContainText("0.000");
  await page.getByTestId("tool-case").filter({ hasText: "order-in-transit" }).click();
  await expect(page.getByText(/get_order_status \{"order_number":"KRT-\d{6}"\} → ok/)).toBeVisible();
  await page.screenshot({ path: shots("44-admin-eval-tools"), fullPage: true });
});
