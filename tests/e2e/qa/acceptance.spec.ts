import { expect, test } from "@playwright/test";
import type { Browser, BrowserContext, Page } from "@playwright/test";

import {
  QA_PASSWORD,
  assertNoBrowserTokenLeak,
  auditRowCount,
  findAdminChangeId,
  loadSeed,
  loginAdmin,
  loginReader,
  randomSuffix,
  registerReader,
  setClock,
} from "./helpers";

async function newQaContext(browser: Browser): Promise<{ context: BrowserContext; page: Page }> {
  const context = await browser.newContext({
    ignoreHTTPSErrors: true,
    viewport: { width: 1280, height: 900 },
  });
  return { context, page: await context.newPage() };
}

test("E01 acceptance scenario with four isolated readers/staff contexts", async ({ browser }) => {
  const seed = loadSeed();
  const run = randomSuffix();
  const r1Username = `qa_e2e_r1_${run}`;
  const r2Username = seed.r2_reader.username;
  const readerPassword = "qa-e2e-acceptance-password-2026";
  const bookTitle = `QA Приёмочная книга ${run}`;
  const inventory1 = `QA-ACC-1-${run}`;
  const inventory2 = `QA-ACC-2-${run}`;

  const contexts: BrowserContext[] = [];
  const open = async (): Promise<Page> => {
    const { context, page } = await newQaContext(browser);
    contexts.push(context);
    return page;
  };

  try {
    const r1Page = await open();
    const r2Page = await open();
    const lPage = await open();
    const aPage = await open();
    await setClock(r1Page, "2026-12-17T12:00:00+05:00");

    // Step 1: R1 self-registers and logs in; R2 is an independent reader.
    await registerReader(r1Page, r1Username, readerPassword);
    await loginReader(r1Page, r1Username, readerPassword);
    await loginReader(r2Page, r2Username, QA_PASSWORD);
    await expect(r1Page.locator("body")).toContainText(r1Username);
    await expect(r2Page.locator("body")).toContainText(r2Username);

    const assertR2Isolated = async (extra: string[] = []): Promise<void> => {
      await r2Page.goto("/account/");
      const body = await r2Page.locator("body").innerText();
      for (const marker of [r1Username, bookTitle, ...extra]) {
        expect(body).not.toContain(marker);
      }
      await expect(r2Page.locator(".status-active-badge")).toHaveCount(0);
      await expect(r2Page.locator(".status-overdue-badge")).toHaveCount(0);
      await expect(r2Page.locator("body")).toContainText("Займов пока нет");
    };
    await assertR2Isolated();

    // Step 2: L creates B1 and copies C1/C2 through the Admin (service-backed).
    await loginAdmin(lPage, seed.librarian.username, QA_PASSWORD);
    await lPage.goto("/admin/catalog/book/add/");
    await lPage.locator("#id_title").fill(bookTitle);
    await lPage
      .locator("#id_category")
      .selectOption(String(seed.catalog.active_category.id));
    await Promise.all([
      lPage.waitForURL((url) => url.pathname === "/admin/catalog/book/"),
      lPage.locator('button[name="_save"]').click(),
    ]);
    const bookId = await findAdminChangeId(lPage, "/admin/catalog/book/", bookTitle);

    const copyIds: string[] = [];
    for (const inventory of [inventory1, inventory2]) {
      await lPage.goto("/admin/catalog/bookcopy/add/");
      await lPage.locator("#id_book").selectOption(bookId);
      await lPage.locator("#id_inventory_number").fill(inventory);
      await Promise.all([
        lPage.waitForURL((url) => url.pathname === "/admin/catalog/bookcopy/"),
        lPage.locator('button[name="_save"]').click(),
      ]);
      copyIds.push(
        await findAdminChangeId(lPage, "/admin/catalog/bookcopy/", inventory),
      );
    }
    const [copy1Id, copy2Id] = copyIds;
    if (!copy1Id || !copy2Id) throw new Error("Expected two copy ids");
    await assertR2Isolated([inventory1, inventory2]);

    // Step 3: R1 searches the catalog and sees availability 2.
    await r1Page.goto("/catalog/");
    await r1Page.locator("#catalog-q").fill(bookTitle);
    await r1Page.getByRole("button", { name: "Найти" }).click();
    await expect(r1Page.locator("#catalog-results")).toContainText(bookTitle);
    await expect(r1Page.locator("#catalog-results")).toContainText("Доступно: 2 экз.");
    await assertR2Isolated([inventory1, inventory2]);

    // Step 4: L issues C1; due date defaults to +14 club days (31.12.2026).
    await lPage.goto("/admin/circulation/loan/issue/");
    await expect(lPage.locator('input[name="due_date"]')).toHaveValue("2026-12-31");
    await lPage.locator('input[name="reader_username"]').fill(r1Username);
    await lPage.locator('select[name="copy"]').selectOption(copy1Id);
    await Promise.all([
      lPage.waitForURL((url) => /\/admin\/circulation\/loan\/\d+\/change\/$/.test(url.pathname)),
      lPage.locator('form.circ-form button[type="submit"]').click(),
    ]);
    const loanMatch = /\/admin\/circulation\/loan\/(\d+)\/change\//.exec(
      new URL(lPage.url()).pathname,
    );
    const loanId = loanMatch?.[1];
    if (!loanId) throw new Error(`Unexpected loan URL: ${lPage.url()}`);
    await expect(lPage.locator("body")).toContainText(bookTitle);
    await expect(lPage.locator("body")).toContainText(inventory1);

    // Step 5: R1 sees the active loan with the due date; R2 sees nothing.
    await r1Page.goto("/account/");
    await expect(r1Page.locator(".status-active-badge")).toHaveCount(1);
    await expect(r1Page.locator("body")).toContainText(bookTitle);
    await expect(r1Page.locator("body")).toContainText("Срок возврата: 31.12.2026");
    await assertR2Isolated([inventory1, inventory2]);
    const foreignLoan = await r2Page.goto(`/account/loans/${loanId}/`);
    expect(foreignLoan?.status()).toBe(404);

    // Step 6: controlled time travel 31.12.2026 23:59:59 -> 01.01.2027 00:00:00.
    await setClock(r1Page, "2026-12-31T23:59:59+05:00");
    await r1Page.goto("/account/");
    await expect(r1Page.locator(".status-active-badge")).toHaveCount(1);
    await expect(r1Page.locator(".status-overdue-badge")).toHaveCount(0);
    await expect(r1Page.locator("body")).toContainText("Просроченных займов нет.");
    await assertR2Isolated([inventory1, inventory2]);

    await setClock(r1Page, "2027-01-01T00:00:00+05:00");
    await r1Page.goto("/account/");
    await expect(r1Page.locator(".status-active-badge")).toHaveCount(0);
    await expect(r1Page.locator(".status-overdue-badge")).toHaveCount(1);
    await expect(r1Page.locator("body")).toContainText(bookTitle);
    await expect(r1Page.locator("body")).toContainText("Срок возврата: 31.12.2026");
    await lPage.goto("/admin/circulation/loan/overdue/");
    await expect(lPage.locator("body")).toContainText(bookTitle);
    await expect(lPage.locator("body")).toContainText(r1Username);
    await lPage.goto("/admin/circulation/loan/active/");
    await expect(lPage.locator("body")).toContainText(bookTitle);
    await expect(lPage.locator("body")).toContainText(r1Username);
    await assertR2Isolated([inventory1, inventory2]);

    // Step 7: L accepts C1 as OK; availability restores to 2 and R1 history keeps the loan.
    await lPage.goto(`/admin/circulation/loan/return/${loanId}/`);
    const hiddenKey = lPage.locator('input[name="idempotency_key"]');
    await expect(hiddenKey).toHaveValue(
      /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i,
    );
    await lPage.locator('input[name="copy_status"][value="OK"]').check();
    await Promise.all([
      lPage.waitForURL((url) => url.pathname === `/admin/circulation/loan/${loanId}/change/`),
      lPage.locator('form.circ-form button[type="submit"]').click(),
    ]);
    await expect(lPage.locator("body")).toContainText("Возврат займа");

    await r1Page.goto("/catalog/");
    await r1Page.locator("#catalog-q").fill(bookTitle);
    await r1Page.getByRole("button", { name: "Найти" }).click();
    await expect(r1Page.locator("#catalog-results")).toContainText("Доступно: 2 экз.");

    await r1Page.goto("/account/");
    await expect(r1Page.locator(".status-active-badge")).toHaveCount(0);
    await expect(r1Page.locator(".status-overdue-badge")).toHaveCount(0);
    await expect(r1Page.locator("body")).toContainText(bookTitle);
    await expect(r1Page.locator("body")).toContainText("Возвращён");
    await expect(r1Page.locator("body")).toContainText("Активных: 0");
    await assertR2Isolated([inventory1, inventory2]);

    // Step 8: exact scenario audit total = 6 through A's Admin audit scope.
    await loginAdmin(aPage, seed.admin.username, QA_PASSWORD);
    const r1Id = await findAdminChangeId(aPage, "/admin/accounts/user/", r1Username);
    const counts = {
      book: await auditRowCount(aPage, { entity_type: "book", entity_id: bookId }),
      copy1: await auditRowCount(aPage, { entity_type: "book_copy", entity_id: copy1Id }),
      copy2: await auditRowCount(aPage, { entity_type: "book_copy", entity_id: copy2Id }),
      user: await auditRowCount(aPage, { entity_type: "user", entity_id: r1Id }),
      loan: await auditRowCount(aPage, { entity_type: "loan", entity_id: loanId }),
    };
    expect(counts).toEqual({ book: 1, copy1: 1, copy2: 1, user: 1, loan: 2 });
    expect(Object.values(counts).reduce((total, value) => total + value, 0)).toBe(6);
    await aPage.goto("/admin/audit/auditevent/");
    await expect(aPage.locator("tbody tr.data-row")).toHaveCount(6);
    await auditRowCount(aPage, { entity_type: "loan", entity_id: loanId });
    await expect(aPage.locator("body")).toContainText("loan.issued");
    await expect(aPage.locator("body")).toContainText("loan.returned");
    await expect(aPage.locator("body")).not.toContainText("loan.return_reversal");
    await auditRowCount(aPage, { entity_type: "book", entity_id: bookId });
    await expect(aPage.locator("body")).toContainText("book.created");
    await auditRowCount(aPage, { entity_type: "user", entity_id: r1Id });
    await expect(aPage.locator("body")).toContainText("user.registered");

    // Browser storage never contains JWT material.
    await assertNoBrowserTokenLeak(r1Page);
    await assertNoBrowserTokenLeak(aPage);
  } finally {
    await Promise.all(contexts.map((context) => context.close()));
  }
});
