import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

import {
  QA_BASE_URL,
  QA_PASSWORD,
  auditRowCount,
  loadSeed,
  loginAdmin,
  randomSuffix,
  setClock,
  setDbFault,
} from "./helpers";

async function waitForHtmx(page: Page): Promise<void> {
  await page.waitForFunction(
    () => Boolean((window as unknown as { htmx?: unknown }).htmx),
  );
}

async function readCatalogAvailability(page: Page, bookId: number): Promise<string> {
  await page.goto(`/catalog/${bookId}/`);
  return page.locator("body").innerText();
}

test("catalog works without JS (GET fallback), hides archived filters and shows archived links as text (Q4)", async ({
  browser,
}) => {
  const seed = loadSeed();
  const context = await browser.newContext({
    javaScriptEnabled: false,
    ignoreHTTPSErrors: true,
    viewport: { width: 1280, height: 900 },
  });
  try {
    const page = await context.newPage();
    const query = `Альфа ${seed.suffix}`;
    const response = await page.goto("/catalog/");
    expect(response?.status()).toBe(200);
    await expect(page.locator("#catalog-filter-form")).toHaveAttribute("method", "get");
    await page.locator("#catalog-q").fill(query);
    await page
      .locator("#catalog-category")
      .selectOption(String(seed.catalog.active_category.id));
    await Promise.all([
      page.waitForURL((url) => url.pathname === "/catalog/"),
      page.getByRole("button", { name: "Найти" }).click(),
    ]);
    const currentUrl = new URL(page.url());
    expect(currentUrl.searchParams.get("q")).toBe(query);
    expect(currentUrl.searchParams.get("category")).toBe(String(seed.catalog.active_category.id));
    await expect(page.locator("#catalog-results")).toContainText(seed.catalog.alpha_book.title);
    await expect(page.locator("#catalog-results")).toContainText("Доступно: 2 экз.");

    await page.goto(`/catalog/?q=${encodeURIComponent(seed.catalog.old_book.title)}`);
    const listText = await page.locator("body").innerText();
    expect(listText).toContain(seed.catalog.old_book.title);
    expect(listText).toContain(seed.catalog.archived_author.name);
    expect(listText).toContain(seed.catalog.archived_category.name);
    const categoryOptions = await page
      .locator("#catalog-category option")
      .evaluateAll((options) => options.map((option) => option.textContent ?? ""));
    expect(categoryOptions).toContain(seed.catalog.active_category.name);
    expect(categoryOptions).not.toContain(seed.catalog.archived_category.name);
    expect(categoryOptions.join(" | ")).not.toContain(seed.catalog.archived_category.name);

    const detail = await page.goto(`/catalog/${seed.catalog.old_book.id}/`);
    expect(detail?.status()).toBe(200);
    const detailText = await page.locator("body").innerText();
    expect(detailText).toContain(seed.catalog.old_book.title);
    expect(detailText).toContain(seed.catalog.archived_author.name);
    expect(detailText).toContain(seed.catalog.archived_category.name);

    await page.goto("/catalog/?category=not-a-category");
    await expect(page.locator("#catalog-results")).toContainText("Ничего не найдено");
  } finally {
    await context.close();
  }
});

test("HTMX catalog requests send HX-Request, Vary header, URL push and back/forward", async ({
  browser,
}) => {
  const seed = loadSeed();
  const context = await browser.newContext({
    ignoreHTTPSErrors: true,
    viewport: { width: 1280, height: 900 },
  });
  try {
    const page = await context.newPage();
    await page.goto("/catalog/");
    await waitForHtmx(page);

    const alphaQuery = `Альфа ${seed.suffix}`;
    const combinedQuery = "Поиск";
    const alphaResponsePromise = page.waitForResponse(
      (response) =>
        response.request().method() === "GET" &&
        new URL(response.url()).pathname === "/catalog/" &&
        response.request().headers()["hx-request"] === "true",
    );
    await page.locator("#catalog-q").fill(alphaQuery);
    await page.getByRole("button", { name: "Найти" }).click();
    const alphaResponse = await alphaResponsePromise;
    expect(alphaResponse.status()).toBe(200);
    expect(alphaResponse.headers()["vary"] ?? "").toContain("HX-Request");
    expect(await alphaResponse.text()).not.toContain("<!DOCTYPE html>");
    await expect(page.locator("#catalog-results")).toContainText(seed.catalog.alpha_book.title);
    await expect(page.locator("#catalog-results")).not.toContainText(seed.catalog.beta_book.title);
    expect(new URL(page.url()).searchParams.get("q")).toBe(alphaQuery);

    const combinedResponsePromise = page.waitForResponse(
      (response) =>
        response.request().method() === "GET" &&
        new URL(response.url()).pathname === "/catalog/" &&
        response.request().headers()["hx-request"] === "true",
    );
    await page.locator("#catalog-q").fill(combinedQuery);
    await page
      .locator("#catalog-category")
      .selectOption(String(seed.catalog.active_category.id));
    await page.getByRole("button", { name: "Найти" }).click();
    const combinedResponse = await combinedResponsePromise;
    expect(combinedResponse.status()).toBe(200);
    expect(combinedResponse.headers()["vary"] ?? "").toContain("HX-Request");
    await expect
      .poll(() => new URL(page.url()).searchParams.get("q"))
      .toBe(combinedQuery);
    await expect
      .poll(() => new URL(page.url()).searchParams.get("category"))
      .toBe(String(seed.catalog.active_category.id));
    const combinedUrl = new URL(page.url());
    expect(combinedUrl.searchParams.get("q")).toBe(combinedQuery);
    expect(combinedUrl.searchParams.get("category")).toBe(String(seed.catalog.active_category.id));
    await expect(page.locator("#catalog-results")).toContainText(seed.catalog.alpha_book.title);
    await expect(page.locator("#catalog-results")).toContainText(seed.catalog.beta_book.title);

    await page.goBack();
    await expect(page).toHaveURL(/\/catalog\/\?q=/);
    expect(new URL(page.url()).searchParams.get("q")).toBe(alphaQuery);
    expect(new URL(page.url()).searchParams.get("category")).toBeNull();
    await expect(page.locator("#catalog-results")).toContainText(seed.catalog.alpha_book.title);
    await expect(page.locator("#catalog-results")).not.toContainText(seed.catalog.beta_book.title);

    await page.goForward();
    await expect(page).toHaveURL(/category=/);
    const forwardUrl = new URL(page.url());
    expect(forwardUrl.searchParams.get("q")).toBe(combinedQuery);
    expect(forwardUrl.searchParams.get("category")).toBe(String(seed.catalog.active_category.id));
    await expect(page.locator("#catalog-results")).toContainText(seed.catalog.beta_book.title);

    await page.reload();
    await expect(page.locator("#catalog-q")).toHaveValue(combinedQuery);
    await expect(page.locator("#catalog-category")).toHaveValue(
      String(seed.catalog.active_category.id),
    );
    await expect(page.locator("#catalog-results")).toContainText(seed.catalog.beta_book.title);

    const fullGet = await page.request.get(`${QA_BASE_URL}/catalog/`);
    expect(fullGet.status()).toBe(200);
    expect(fullGet.headers()["vary"] ?? "").toContain("HX-Request");
  } finally {
    await context.close();
  }
});

test("three failed HTMX swaps do not duplicate Stimulus handlers", async ({ browser }) => {
  const seed = loadSeed();
  const context = await browser.newContext({
    ignoreHTTPSErrors: true,
    viewport: { width: 1280, height: 900 },
  });
  try {
    const page = await context.newPage();
    await page.goto("/catalog/");
    await waitForHtmx(page);
    let htmxCatalogRequests = 0;
    page.on("request", (request) => {
      if (
        request.method() === "GET" &&
        new URL(request.url()).pathname === "/catalog/" &&
        request.headers()["hx-request"] === "true"
      ) {
        htmxCatalogRequests += 1;
      }
    });

    await setDbFault(page, true);
    try {
      for (let attempt = 1; attempt <= 3; attempt += 1) {
        const responsePromise = page.waitForResponse(
          (response) =>
            response.request().method() === "GET" &&
            new URL(response.url()).pathname === "/catalog/" &&
            response.request().headers()["hx-request"] === "true",
        );
        await page.locator("#catalog-q").fill(`сбой-${attempt}-${seed.suffix}`);
        await page.getByRole("button", { name: "Найти" }).click();
        const response = await responsePromise;
        expect(response.status()).toBe(200);
        expect(await response.text()).toContain("Не удалось загрузить каталог");
        await expect(page.locator("#catalog-results")).toContainText(
          "Не удалось загрузить каталог",
        );
        await expect(page.locator("#catalog-region")).toHaveCount(1);
        await expect(page.locator("#catalog-region")).toHaveAttribute(
          "data-controller",
          "form-feedback",
        );
        await expect(page.locator("#catalog-region")).toHaveAttribute(
          "data-form-feedback-connected",
          "true",
        );
        expect(htmxCatalogRequests).toBe(attempt);
      }
    } finally {
      await setDbFault(page, false);
    }

    // A single subsequent action must issue exactly one request (duplicated
    // Stimulus submit handlers would either double-submit or block it).
    const before = htmxCatalogRequests;
    const successResponsePromise = page.waitForResponse(
      (response) =>
        response.request().method() === "GET" &&
        new URL(response.url()).pathname === "/catalog/" &&
        response.request().headers()["hx-request"] === "true",
    );
    await page.locator("#catalog-q").fill(`Альфа ${seed.suffix}`);
    await page.getByRole("button", { name: "Найти" }).click();
    const successResponse = await successResponsePromise;
    expect(successResponse.status()).toBe(200);
    await expect(page.locator("#catalog-results")).toContainText(seed.catalog.alpha_book.title);
    expect(htmxCatalogRequests).toBe(before + 1);
    await expect(page.locator("#catalog-region")).toHaveCount(1);
    await expect(page.locator("#catalog-region")).toHaveAttribute(
      "data-form-feedback-connected",
      "true",
    );
  } finally {
    await context.close();
  }
});

test("double submit of registration, issue and return keeps invariants and hidden UUID", async ({
  browser,
}) => {
  const seed = loadSeed();
  const run = randomSuffix();
  const context = await browser.newContext({
    ignoreHTTPSErrors: true,
    viewport: { width: 1280, height: 900 },
  });
  try {
    const page = await context.newPage();
    await page.goto("/catalog/");
    await setClock(page, "2026-12-17T12:00:00+05:00");

    // Registration double submit: Stimulus guard lets one POST through.
    const username = `qa_e2e_dblreg_${run}`;
    const password = "qa-e2e-double-password-2026";
    await page.goto("/auth/register/");
    await page.locator("#id_username").fill(username);
    await page.locator("#id_last_name").fill("Двойной");
    await page.locator("#id_first_name").fill("Читатель");
    await page.locator("#id_patronymic").fill("");
    await page.locator("#id_faculty").fill("QA");
    await page.locator("#id_group").fill("QA-1");
    await page.locator("#id_password").fill(password);
    await page.locator("#id_confirm_password").fill(password);
    let registrationPosts = 0;
    page.on("request", (request) => {
      if (
        request.method() === "POST" &&
        new URL(request.url()).pathname === "/auth/register/"
      ) {
        registrationPosts += 1;
      }
    });
    await page.evaluate(() => {
      const form = document.querySelector<HTMLFormElement>(
        'form[aria-label="Форма регистрации"]',
      );
      if (!form) throw new Error("Registration form not found");
      form.requestSubmit();
      form.requestSubmit();
    });
    await page.waitForURL((url) => url.pathname === "/auth/login/");
    await expect(page.locator("body")).toContainText("Аккаунт создан. Теперь войдите.");
    expect(registrationPosts).toBe(1);
    // The account exists exactly once (duplicate username is rejected).
    await page.goto("/auth/register/");
    await page.locator("#id_username").fill(username);
    await page.locator("#id_last_name").fill("Двойной");
    await page.locator("#id_first_name").fill("Читатель");
    await page.locator("#id_patronymic").fill("");
    await page.locator("#id_faculty").fill("QA");
    await page.locator("#id_group").fill("QA-1");
    await page.locator("#id_password").fill(password);
    await page.locator("#id_confirm_password").fill(password);
    await page.getByRole("button", { name: "Зарегистрироваться" }).click();
    await expect(page.locator("body")).toContainText(
      "Это имя пользователя уже занято. Выберите другое — регистр букв не важен.",
    );

    // Issue double submit: one active loan invariant, availability 2 -> 1.
    await loginAdmin(page, seed.librarian.username, QA_PASSWORD);
    const copy1 = seed.catalog.double_book.copies[0];
    if (!copy1) throw new Error("Expected double book copy 1");
    await page.goto("/admin/circulation/loan/issue/");
    await expect(page.locator('input[name="due_date"]')).toHaveValue("2026-12-31");
    await page.locator('input[name="reader_username"]').fill(seed.double_reader.username);
    await page.locator('select[name="copy"]').selectOption(String(copy1.id));
    const issueStatuses = await page.evaluate(async () => {
      const form = document.querySelector<HTMLFormElement>("form.circ-form");
      if (!form) throw new Error("Issue form not found");
      const send = async (): Promise<number> => {
        const response = await fetch(form.action || window.location.href, {
          method: "POST",
          body: new FormData(form),
          redirect: "follow",
        });
        return response.status;
      };
      const results = await Promise.all([send(), send()]);
      return results.sort((left, right) => left - right);
    });
    expect(issueStatuses[0]).toBe(200);
    expect([400, 409]).toContain(issueStatuses[1]);

    await page.goto("/admin/circulation/loan/active/");
    const activeRows = page
      .locator("table.circ-table tbody tr")
      .filter({ hasText: seed.double_reader.username });
    await expect(activeRows).toHaveCount(1);
    const loanHref = await activeRows.locator('a[href*="/change/"]').first().getAttribute("href");
    const loanMatch = /\/admin\/circulation\/loan\/(\d+)\/change\//.exec(loanHref ?? "");
    const loanId = loanMatch?.[1];
    if (!loanId) throw new Error(`Unexpected loan link: ${loanHref}`);
    const detailAfterIssue = await readCatalogAvailability(page, seed.catalog.double_book.id);
    expect(detailAfterIssue).toContain("Доступно: 1 экз.");

    // Return double submit: both requests carry the same hidden idempotency UUID.
    await page.goto(`/admin/circulation/loan/return/${loanId}/`);
    const hiddenKey = page.locator('input[name="idempotency_key"]');
    const keyValue = await hiddenKey.inputValue();
    expect(keyValue).toMatch(
      /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i,
    );
    const returnBodies: string[] = [];
    page.on("request", (request) => {
      if (
        request.method() === "POST" &&
        new URL(request.url()).pathname === `/admin/circulation/loan/return/${loanId}/`
      ) {
        returnBodies.push(request.postData() ?? "");
      }
    });
    const returnStatuses = await page.evaluate(async () => {
      const form = document.querySelector<HTMLFormElement>("form.circ-form");
      if (!form) throw new Error("Return form not found");
      const send = async (): Promise<number> => {
        const response = await fetch(form.action || window.location.href, {
          method: "POST",
          body: new FormData(form),
          redirect: "follow",
        });
        return response.status;
      };
      const results = await Promise.all([send(), send()]);
      return results;
    });
    expect(returnStatuses).toEqual([200, 200]);
    expect(returnBodies.length).toBe(2);
    for (const body of returnBodies) {
      expect(body).toContain("idempotency_key");
      expect(body).toContain(keyValue);
    }
    const detailAfterReturn = await readCatalogAvailability(page, seed.catalog.double_book.id);
    expect(detailAfterReturn).toContain("Доступно: 2 экз.");

    const loanAuditCount = await auditRowCount(page, {
      entity_type: "loan",
      entity_id: loanId,
    });
    expect(loanAuditCount).toBe(2);
    await page.goto(`/admin/circulation/loan/${loanId}/change/`);
    await expect(page.locator("body")).toContainText("Возвращён");
  } finally {
    await context.close();
  }
});

test("catalog is keyboard accessible and reflows at 390px and 200% zoom", async ({ browser }) => {
  const seed = loadSeed();
  const context = await browser.newContext({
    ignoreHTTPSErrors: true,
    viewport: { width: 1280, height: 900 },
  });
  try {
    const page = await context.newPage();
    await page.goto("/catalog/");
    await waitForHtmx(page);

    await page.keyboard.press("Tab");
    const focusedText = await page.evaluate(() => document.activeElement?.textContent ?? "");
    expect(focusedText).toContain("Перейти к содержанию");
    await page.keyboard.press("Enter");
    await expect(page.locator("#main-content")).toBeFocused();

    await expect(page.locator('label[for="catalog-q"]')).toBeVisible();
    await expect(page.locator('label[for="catalog-category"]')).toBeVisible();
    await expect(page.locator('label[for="catalog-available"]')).toBeVisible();
    await expect(page.getByRole("button", { name: "Найти" })).toBeVisible();
    await expect(
      page.getByRole("link", { name: /Подробнее о книге «/ }).first(),
    ).toBeVisible();

    await page.locator("#catalog-q").focus();
    const focusStyle = await page.locator("#catalog-q").evaluate((element) => {
      const style = getComputedStyle(element);
      return { outline: style.outlineStyle, boxShadow: style.boxShadow };
    });
    expect(focusStyle.outline !== "none" || focusStyle.boxShadow !== "none").toBe(true);

    const alphaQuery = `Альфа ${seed.suffix}`;
    await page.locator("#catalog-q").fill(alphaQuery);
    const responsePromise = page.waitForResponse(
      (response) =>
        response.request().method() === "GET" &&
        new URL(response.url()).pathname === "/catalog/" &&
        response.request().headers()["hx-request"] === "true",
    );
    await page.locator("#catalog-q").press("Enter");
    await responsePromise;
    await expect(page.locator("#catalog-results")).toContainText(seed.catalog.alpha_book.title);

    await page.setViewportSize({ width: 390, height: 900 });
    await page.goto("/catalog/");
    await waitForHtmx(page);
    const narrowOverflow = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      clientWidth: document.documentElement.clientWidth,
    }));
    expect(narrowOverflow.scrollWidth).toBeLessThanOrEqual(narrowOverflow.clientWidth + 1);
    await page.goto(`/catalog/${seed.catalog.alpha_book.id}/`);
    const narrowDetail = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      clientWidth: document.documentElement.clientWidth,
    }));
    expect(narrowDetail.scrollWidth).toBeLessThanOrEqual(narrowDetail.clientWidth + 1);

    await page.setViewportSize({ width: 1280, height: 900 });
    await page.goto("/catalog/");
    await waitForHtmx(page);
    const zoomOverflow = await page.evaluate(() => {
      document.documentElement.style.zoom = "2";
      const result = {
        scrollWidth: document.documentElement.scrollWidth,
        clientWidth: document.documentElement.clientWidth,
      };
      document.documentElement.style.zoom = "";
      return result;
    });
    expect(zoomOverflow.scrollWidth).toBeLessThanOrEqual(zoomOverflow.clientWidth + 1);
    await page.setViewportSize({ width: 640, height: 900 });
    const reflowOverflow = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      clientWidth: document.documentElement.clientWidth,
    }));
    expect(reflowOverflow.scrollWidth).toBeLessThanOrEqual(reflowOverflow.clientWidth + 1);
  } finally {
    await context.close();
  }
});
