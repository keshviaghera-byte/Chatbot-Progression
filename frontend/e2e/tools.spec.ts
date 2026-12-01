import { expect, test, type Page } from "./fixtures";

// V4: an admin switches tools on; a customer's reply shows what the assistant looked up (fake provider).

const ADMIN = { email: "admin@example.com", password: "e2e-admin-password-1" };
const shots = (name: string) => `e2e/screenshots/${name}.png`;

async function login(page: Page) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(ADMIN.email);
  await page.getByLabel("Password").fill(ADMIN.password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByLabel("Message")).toBeVisible();
}

async function setTools(page: Page, on: boolean) {
  await page.goto("/admin/tools");
  const toggle = page.getByLabel("Let the assistant use tools");
  if ((await toggle.isChecked()) !== on) {
    await toggle.click();
    await page.getByRole("button", { name: "Save settings" }).click();
    await expect(page.getByRole("status").filter({ hasText: "Saved." })).toBeVisible();
  }
}

test("tool steps are shown above the reply, the progress note is not part of it, and they survive a reload", async ({ page }) => {
  await login(page);
  await setTools(page, true);

  await page.goto("/");
  await page.getByLabel("Message").fill("How do I reach you? [fake:tool:get_business_info] [fake:tool_note] [fake:slow]");
  await page.getByLabel("Message").press("Enter");

  const reply = page.getByTestId("assistant-message").last();
  const step = reply.getByTestId("tool-step");
  await expect(step).toHaveText(/Get the shop's contact details/);
  await expect(step).toHaveAttribute("data-status", "ok");
  await expect(reply).toContainText("(fake reply) Tool results:");
  await expect(page.getByRole("button", { name: "Stop" })).toBeHidden();
  // The model's "Let me check." was a progress note: it is not in the answer bubble.
  await expect(reply.locator(".bg-muted")).not.toContainText("Let me check.");
  await page.screenshot({ path: shots("50-chat-tool-steps"), fullPage: true });

  await page.reload();
  const again = page.getByTestId("assistant-message").last();
  await expect(again.getByTestId("tool-step")).toHaveText(/Get the shop's contact details/);
  await expect(again).not.toContainText("Let me check.");

  // A step that couldn't run is shown as such (invalid arguments never reach the tool).
  await page.goto("/");
  await page.getByLabel("Message").fill('Price? [fake:tool:lookup_product {"sku": "nope"}]');
  await page.getByLabel("Message").press("Enter");
  const bad = page.getByTestId("assistant-message").last().getByTestId("tool-step");
  await expect(bad).toHaveAttribute("data-status", "invalid_args");
  await expect(bad).toContainText("couldn't use the request");

  await setTools(page, false); // other specs expect plain replies
});

test("a support ticket is only created after the customer confirms the card", async ({ page }) => {
  await login(page);
  await setTools(page, true);

  const ask = (text: string) =>
    `${text} [fake:tool:create_support_ticket {"topic": "delivery", "description": "Parcel marked delivered but never arrived."}]`;

  // Cancel: nothing is created.
  await page.goto("/");
  await page.getByLabel("Message").fill(ask("I need a person."));
  await page.getByLabel("Message").press("Enter");
  let card = page.getByTestId("action-card").last();
  await expect(card).toHaveAttribute("data-status", "awaiting_confirmation");
  await card.getByRole("button", { name: "Cancel" }).click();
  await expect(card).toHaveAttribute("data-status", "rejected");
  await expect(card).toContainText("Nothing was done.");

  // Confirm: one ticket, and the assistant says so.
  await page.goto("/");
  await page.getByLabel("Message").fill(ask("Please raise a ticket."));
  await page.getByLabel("Message").press("Enter");
  card = page.getByTestId("action-card").last();
  await expect(card).toContainText("Create a support ticket?");
  await expect(card).toContainText("Parcel marked delivered but never arrived.");
  await expect(page.getByTestId("tool-step").last()).toHaveAttribute("data-status", "awaiting_confirmation");
  await page.screenshot({ path: shots("51-chat-confirm-card"), fullPage: true });
  await card.getByRole("button", { name: "Confirm" }).click();
  await expect(card).toHaveAttribute("data-status", "confirmed");
  await expect(card).toContainText(/Ticket TKT-\d{6}/);
  const reference = (await card.textContent())!.match(/TKT-\d{6}/)![0];
  await expect(page.getByTestId("assistant-message").last()).toContainText(`support ticket ${reference}`);
  await expect(card.getByRole("button", { name: "Confirm" })).toHaveCount(0);

  await page.reload();
  await expect(page.getByTestId("action-card").last()).toHaveAttribute("data-status", "confirmed");

  // The admin sees it in Admin → Tickets and can close it.
  await page.goto("/admin/tickets");
  const row = page.getByTestId("ticket").filter({ hasText: reference });
  await expect(row).toContainText("Delivery");
  await page.screenshot({ path: shots("52-admin-tickets"), fullPage: true });
  await row.getByRole("button", { name: "Close" }).click();
  await expect(page.getByTestId("ticket").filter({ hasText: reference })).toHaveCount(0);
  await page.getByRole("tab", { name: "closed" }).click();
  await expect(page.getByTestId("ticket").filter({ hasText: reference })).toBeVisible();

  await setTools(page, false);
});

test("a tool switched off in Admin → Tools is no longer used, and the call log shows what ran", async ({ page }) => {
  await login(page);
  await setTools(page, true);

  // Switch one tool off: the model is no longer offered it, so no step appears.
  await page.goto("/admin/tools");
  const card = page.locator('[data-tool="get_business_info"]');
  await expect(card).toContainText("Read-only");
  const before = await page.getByTestId("tools-cost").textContent();
  await card.getByLabel("Use “Shop contact details”").uncheck();
  await expect(page.getByTestId("tools-cost")).not.toHaveText(before!);
  await page.screenshot({ path: shots("53-admin-tools"), fullPage: true });
  await page.getByRole("button", { name: "Save settings" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Saved." })).toBeVisible();

  await page.goto("/");
  await page.getByLabel("Message").fill("How do I reach you? [fake:tool:get_business_info]");
  await page.getByLabel("Message").press("Enter");
  const reply = page.getByTestId("assistant-message").last();
  await expect(reply).toContainText("(fake reply)");
  await expect(reply.getByTestId("tool-step")).toHaveCount(0);

  // Back on: it runs, and the call log lists it.
  await page.goto("/admin/tools");
  await page.locator('[data-tool="get_business_info"]').getByLabel("Use “Shop contact details”").check();
  await page.getByRole("button", { name: "Save settings" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Saved." })).toBeVisible();
  await page.goto("/");
  await page.getByLabel("Message").fill("And your contact? [fake:tool:get_business_info]");
  await page.getByLabel("Message").press("Enter");
  await expect(page.getByTestId("assistant-message").last().getByTestId("tool-step")).toHaveAttribute("data-status", "ok");

  await page.goto("/admin/tools");
  await page.getByRole("tab", { name: "Call log" }).click();
  await page.getByLabel("Filter by tool").selectOption("get_business_info");
  await page.getByRole("button", { name: "Filter" }).click();
  await expect(page.getByTestId("tool-call").first()).toContainText("Get the shop's contact details");
  await expect(page.getByTestId("tool-call").first()).toContainText("admin@example.com");

  await setTools(page, false);
});
