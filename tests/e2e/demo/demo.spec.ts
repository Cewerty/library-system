import { expect, test } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

import {
  QA_PASSWORD,
  loadSeed,
  loginAdmin,
  loginReader,
  randomSuffix,
  registerReader,
} from "../qa/helpers";

test("DEMO library system walkthrough", async ({ browser }) => {
  const seed = loadSeed();
  const run = randomSuffix();
  const username = `demo_reader_${run}`;
  const password = "qa-e2e-demo-password-2026";
  const book = seed.catalog.double_book;
  const copy = book.copies[0];
  if (!copy) {
    throw new Error("QA seed has no double_book copy for the demo");
  }
  const videoDir = process.env.PLAYWRIGHT_VIDEO_DIR ?? path.resolve("test-results", "demo-video");
  const rawVideoDir =
    process.env.PLAYWRIGHT_RAW_VIDEO_DIR ?? path.resolve("test-results", "demo-raw");
  const outputVideo = path.resolve(videoDir, "library-system-demo.webm");

  const context = await browser.newContext({
    ignoreHTTPSErrors: true,
    locale: "ru-RU",
    viewport: { width: 1280, height: 800 },
    recordVideo: {
      dir: rawVideoDir,
      size: { width: 1280, height: 800 },
    },
  });
  const page = await context.newPage();
  const video = page.video();
  try {
    // 1. Anonymous catalog and book card.
    await page.goto("/catalog/");
    await expect(page.locator("body")).toContainText("Каталог книг");
    await page.locator("#catalog-q").fill("QA");
    await page.getByRole("button", { name: "Найти" }).click();
    await expect(page.locator("#catalog-results")).toContainText(book.title);
    await page.goto(`/catalog/${book.id}/`);
    await expect(page.locator("body")).toContainText(book.title);
    await expect(page.locator("body")).toContainText("Доступно");

    // 2. Self-registration and reader cabinet.
    await registerReader(page, username, password);
    await loginReader(page, username, password);
    await expect(page.locator("body")).toContainText(username);
    await expect(page.locator("body")).toContainText("Займов пока нет");

    // 3. Librarian issues the book to the new reader.
    await context.clearCookies();
    await loginAdmin(page, seed.librarian.username, QA_PASSWORD);
    await page.goto("/admin/circulation/loan/issue/");
    await page.locator('input[name="reader_username"]').fill(username);
    await page.locator('select[name="copy"]').selectOption(String(copy.id));
    await Promise.all([
      page.waitForURL((url) => /\/admin\/circulation\/loan\/\d+\/change\/$/.test(url.pathname)),
      page.locator('form.circ-form button[type="submit"]').click(),
    ]);
    const loanMatch = /\/admin\/circulation\/loan\/(\d+)\/change\//.exec(
      new URL(page.url()).pathname,
    );
    const loanId = loanMatch?.[1];
    if (!loanId) {
      throw new Error(`Unexpected loan URL: ${page.url()}`);
    }
    await expect(page.locator("body")).toContainText(book.title);

    // 4. Reader sees the active loan in the cabinet.
    await context.clearCookies();
    await loginReader(page, username, password);
    await page.goto("/account/");
    await expect(page.locator(".status-active-badge")).toHaveCount(1);
    await expect(page.locator("body")).toContainText(book.title);
    await expect(page.locator("body")).toContainText("Срок возврата:");

    // 5. Librarian records the return.
    await context.clearCookies();
    await loginAdmin(page, seed.librarian.username, QA_PASSWORD);
    await page.goto(`/admin/circulation/loan/return/${loanId}/`);
    await page.locator('input[name="copy_status"][value="OK"]').check();
    await Promise.all([
      page.waitForURL((url) => url.pathname === `/admin/circulation/loan/${loanId}/change/`),
      page.locator('form.circ-form button[type="submit"]').click(),
    ]);
    await expect(page.locator("body")).toContainText("Возврат займа");

    // 6. Reader history and catalog availability are updated.
    await context.clearCookies();
    await loginReader(page, username, password);
    await page.goto("/account/");
    await expect(page.locator(".status-active-badge")).toHaveCount(0);
    await expect(page.locator("body")).toContainText("Возвращён");
    await page.goto("/catalog/");
    await page.locator("#catalog-q").fill(book.title);
    await page.getByRole("button", { name: "Найти" }).click();
    await expect(page.locator("#catalog-results")).toContainText("Доступно: 2 экз.");

    // 7. Admin sees the audit trail of the scenario.
    await context.clearCookies();
    await loginAdmin(page, seed.admin.username, QA_PASSWORD);
    await page.goto("/admin/audit/auditevent/");
    await expect(page.locator("body")).toContainText("user.registered");
    await expect(page.locator("body")).toContainText("loan.issued");
    await expect(page.locator("body")).toContainText("loan.returned");
  } finally {
    await context.close();
    if (video) {
      fs.mkdirSync(videoDir, { recursive: true });
      await video.saveAs(outputVideo);
      console.log(`DEMO_VIDEO=${outputVideo}`);
    }
  }
});
