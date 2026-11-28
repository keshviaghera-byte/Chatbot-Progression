import { test as base, expect, type BrowserContext } from "@playwright/test";

/**
 * Every e2e test fails on a Content-Security-Policy violation (docs/v2-architecture.md §21, step 7):
 * Chromium reports each one as a console error "Refused to … because it violates … Content Security Policy".
 * Covers the default `page` and any context a test opens itself with `browser.newContext()`.
 */
export const test = base.extend<{ cspGuard: void }>({
  cspGuard: [
    async ({ context, browser }, use) => {
      const violations: string[] = [];
      const watch = (ctx: BrowserContext) =>
        ctx.on("console", (msg) => {
          if (msg.type() === "error" && /Content.Security.Policy/i.test(msg.text())) violations.push(msg.text());
        });
      watch(context);
      const original = browser.newContext.bind(browser);
      browser.newContext = async (...args) => {
        const ctx = await original(...args);
        watch(ctx);
        return ctx;
      };
      await use();
      browser.newContext = original;
      expect(violations, "Content-Security-Policy violations").toEqual([]);
    },
    { auto: true },
  ],
});

export { expect };
export type { Page } from "@playwright/test";
