import { expect, test, type Page } from "./fixtures";

// V5: memory from the admin switch to the customer's Memory page (fake LLM: [fake:memory {...}] markers make the
// extraction propose a memory; the e2e stack runs the real embedder).

const ADMIN = { email: "admin@example.com", password: "e2e-admin-password-1" };
const shots = (name: string) => `e2e/screenshots/${name}.png`;
const remember = (text: string, fields: Record<string, string>) => `${text} [fake:memory ${JSON.stringify({ op: "add", ...fields })}]`;

async function login(page: Page) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(ADMIN.email);
  await page.getByLabel("Password").fill(ADMIN.password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByLabel("Message")).toBeVisible({ timeout: 15_000 });
}

async function setMemory(page: Page, on: boolean) {
  await page.goto("/admin/memory");
  const toggle = page.getByLabel("Remember things about customers");
  if ((await toggle.isChecked()) !== on) {
    await toggle.click();
    await page.getByRole("button", { name: "Save settings" }).click();
    await expect(page.getByRole("status").filter({ hasText: "Saved." })).toBeVisible();
  }
}

async function send(page: Page, text: string) {
  await page.getByLabel("Message").fill(text);
  await page.getByLabel("Message").press("Enter");
  const reply = page.getByTestId("assistant-message").last();
  await expect(reply).toContainText("(fake reply)");
  return reply;
}

test("memory: opt in, remember, use, edit, undo, temporary chats, the Memory page and Admin numbers", async ({ page }) => {
  test.setTimeout(150_000);
  await login(page);
  await setMemory(page, true);

  // The chat asks once.
  await page.goto("/");
  const banner = page.getByTestId("memory-opt-in");
  await expect(banner).toContainText("Let the assistant remember");
  await banner.getByRole("button", { name: "Turn on" }).click();
  await expect(banner).toHaveCount(0);

  // "Remember…" is saved in the same reply, with Undo.
  let reply = await send(
    page,
    remember("Please always reply in Hindi from now on.", { kind: "preference", key: "reply_language", text: "Prefers replies in Hindi." }),
  );
  await expect(reply.getByTestId("memory-change")).toContainText("Memory updated: Prefers replies in Hindi.");
  await page.screenshot({ path: shots("60-chat-memory-updated"), fullPage: true });

  // A new chat uses it.
  await page.goto("/");
  reply = await send(page, "What are your delivery options?");
  await expect(reply.getByTestId("memories-used")).toContainText("Used 1 memory");

  // Undo right from the chat.
  await page.goto("/");
  reply = await send(page, remember("Remember my shoe size is 9 UK.", { kind: "profile", key: "shoe_size", text: "Shoe size 9 UK." }));
  await reply.getByTestId("memory-change").getByRole("button", { name: "Undo" }).click();
  await expect(reply.getByTestId("memory-change")).toContainText("Undone: Shoe size 9 UK.");

  // A temporary chat neither remembers nor uses memory.
  await page.goto("/");
  await page.getByLabel("Temporary chat").check();
  reply = await send(page, remember("Remember I live in Pune.", { kind: "profile", key: "city", text: "Lives in Pune." }));
  await expect(page.getByTestId("temporary-badge")).toBeVisible();
  await expect(reply.getByTestId("memory-change")).toHaveCount(0);
  await expect(reply.getByTestId("memories-used")).toHaveCount(0);

  // The Memory page: see where it came from, edit, then delete everything.
  await page.goto("/memory");
  const list = page.getByTestId("memory-list-preference");
  await expect(list).toContainText("Prefers replies in Hindi.");
  await expect(list).toContainText("You wrote:");
  await expect(page.getByTestId("memory-list-profile")).toHaveCount(0); // shoe size undone, Pune never stored
  await page.screenshot({ path: shots("61-memory-page"), fullPage: true });
  await page.getByRole("button", { name: "Edit “Prefers replies in Hindi.”" }).click();
  await page.getByLabel("Memory text").fill("Prefers replies in English.");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(list).toContainText("Prefers replies in English.");

  // Admin numbers never show what is remembered.
  await page.goto("/admin/memory");
  const stats = page.getByTestId("memory-stats");
  await expect(stats).toContainText("Customers with memory on");
  await expect(stats).not.toContainText("English");
  await page.screenshot({ path: shots("62-admin-memory"), fullPage: true });

  await page.goto("/memory");
  await page.getByRole("button", { name: "Delete all memories" }).click();
  await page.getByRole("button", { name: "Yes, delete all" }).click();
  await expect(page.getByText("Nothing is remembered yet.")).toBeVisible();

  await setMemory(page, false); // other specs expect memory off
});
