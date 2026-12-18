import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

import {
  QA_BASE_URL,
  QA_PASSWORD,
  QA_RECOVERY_NEW_PASSWORD,
  assertNoBrowserTokenLeak,
  findAdminChangeId,
  loadSeed,
  loginAdmin,
  loginReader,
  randomSuffix,
  setDbFault,
  setValkeyFault,
} from "./helpers";

test("isolated JWT/Admin cookies and independent logout flash", async ({ browser }) => {
  const seed = loadSeed();
  const context = await browser.newContext({
    ignoreHTTPSErrors: true,
    viewport: { width: 1280, height: 900 },
  });
  try {
    const readerPage = await context.newPage();
    await loginReader(readerPage, seed.logout_reader.username, QA_PASSWORD);
    const cookiesAfterLogin = await context.cookies();
    const access = cookiesAfterLogin.find((cookie) => cookie.name === "__Host-library_access");
    const refresh = cookiesAfterLogin.find((cookie) => cookie.name === "__Secure-library_refresh");
    const csrf = cookiesAfterLogin.find((cookie) => cookie.name === "__Host-library_csrf");
    for (const cookie of [access, refresh, csrf]) {
      expect(cookie).toBeDefined();
      if (!cookie) throw new Error("Expected cookie");
      expect(cookie.secure).toBe(true);
      expect(cookie.httpOnly).toBe(cookie.name === "__Host-library_csrf" ? false : true);
      if (cookie.name !== "__Host-library_csrf") {
        expect(cookie.sameSite).toBe("Lax");
      }
    }
    expect(access?.path).toBe("/");
    expect(refresh?.path).toBe("/auth/session/");
    expect(csrf?.path).toBe("/");
    await assertNoBrowserTokenLeak(readerPage);
    expect(await readerPage.content()).not.toContain(access?.value ?? "__missing__");
    expect(await readerPage.content()).not.toContain(refresh?.value ?? "__missing__");
    await expect(readerPage.locator("body")).toContainText(seed.logout_reader.username);

    let catalogCookieHeader = "";
    readerPage.on("request", (request) => {
      if (new URL(request.url()).pathname === "/catalog/") {
        catalogCookieHeader = request.headers()["cookie"] ?? "";
      }
    });
    await readerPage.goto("/catalog/");
    expect(catalogCookieHeader).not.toContain("__Secure-library_admin_session");

    const adminPage = await context.newPage();
    await loginAdmin(adminPage, seed.librarian.username, QA_PASSWORD);
    const adminCookies = await context.cookies();
    const adminSession = adminCookies.find(
      (cookie) => cookie.name === "__Secure-library_admin_session",
    );
    expect(adminSession).toBeDefined();
    if (!adminSession) throw new Error("Expected admin session cookie");
    expect(adminSession.path).toBe("/admin/");
    expect(adminSession.secure).toBe(true);
    expect(adminSession.httpOnly).toBe(true);
    expect(adminSession.sameSite).toBe("Lax");
    expect(adminSession.expires).toBeGreaterThan(Date.now() / 1000 + 7 * 60 * 60);
    await assertNoBrowserTokenLeak(adminPage);
    await assertNoBrowserTokenLeak(readerPage);

    await readerPage.goto("/account/");
    await expect(readerPage.locator("body")).toContainText(seed.logout_reader.username);
    await adminPage.goto("/admin/");
    await expect(adminPage).toHaveURL(/\/admin\/$/);

    // Admin logout must not affect the JWT session in the same browser context.
    await adminPage.evaluate(() => {
      const form = document.querySelector<HTMLFormElement>('form[action="/admin/logout/"]');
      if (!form) throw new Error("Admin logout form not found");
      form.requestSubmit();
    });
    await adminPage.waitForURL((url) => url.pathname === "/admin/login/");
    await readerPage.goto("/account/");
    await expect(readerPage).toHaveURL(/\/account\/$/);
    await expect(readerPage.locator("body")).toContainText(seed.logout_reader.username);

    // Standard JWT logout via the header form shows the ADR-0019 flash.
    await loginAdmin(adminPage, seed.librarian.username, QA_PASSWORD);
    // Reload fixes the reader page CSRF token rotated by the second admin login.
    await readerPage.goto("/account/");
    const logoutForm = readerPage.locator('form[action="/auth/session/logout/"]');
    await expect(logoutForm).toHaveCount(1);
    await Promise.all([
      readerPage.waitForURL((url) => url.pathname === "/auth/login/"),
      logoutForm.locator('button[type="submit"]').click(),
    ]);
    await expect(readerPage.locator("body")).toContainText("Вы вышли из аккаунта.");
    const cookiesAfterLogout = await context.cookies();
    expect(cookiesAfterLogout.some((cookie) => cookie.name === "__Host-library_access")).toBe(false);
    expect(cookiesAfterLogout.some((cookie) => cookie.name === "__Secure-library_refresh")).toBe(false);
    await adminPage.goto("/admin/");
    await expect(adminPage).toHaveURL(/\/admin\/$/);
  } finally {
    await context.close();
  }
});

test("recovery form accepts leading-zero code and does not echo secrets", async ({ browser }) => {
  const seed = loadSeed();
  const context = await browser.newContext({ ignoreHTTPSErrors: true });
  try {
    const page = await context.newPage();
    await page.goto("/auth/recovery/");
    const codeInput = page.locator('input[name="code"]');
    await expect(codeInput).toHaveAttribute("inputmode", "numeric");
    await codeInput.fill("1234567");
    await page.locator('input[name="password"]').fill(QA_RECOVERY_NEW_PASSWORD);
    await page.locator('input[name="confirm_password"]').fill(QA_RECOVERY_NEW_PASSWORD);
    await page.getByRole("button", { name: "Установить новый пароль" }).click();
    await expect(page.locator("body")).toContainText("Код недействителен");
    await expect(codeInput).toHaveValue("");
    await expect(page.locator('input[name="password"]')).toHaveValue("");

    await codeInput.fill(seed.recovery_reader.code);
    await expect(codeInput).toHaveValue("00123456");
    await page.locator('input[name="password"]').fill(QA_RECOVERY_NEW_PASSWORD);
    await page.locator('input[name="confirm_password"]').fill(QA_RECOVERY_NEW_PASSWORD);
    await Promise.all([
      page.waitForURL((url) => url.pathname === "/auth/login/"),
      page.getByRole("button", { name: "Установить новый пароль" }).click(),
    ]);
    await expect(page.locator("body")).toContainText("Пароль изменён. Войдите с новым паролем.");

    await page.goto("/auth/login/");
    await page.locator("#id_username").fill(seed.recovery_reader.username);
    await page.locator("#id_password").fill(seed.recovery_reader.old_password);
    await page.getByRole("button", { name: "Войти" }).click();
    await expect(page).toHaveURL(/\/auth\/login\/$/);
    await expect(page.locator("body")).toContainText("Не удалось войти. Проверьте имя пользователя и пароль.");

    await page.locator("#id_username").fill(seed.recovery_reader.username);
    await page.locator("#id_password").fill(QA_RECOVERY_NEW_PASSWORD);
    await Promise.all([
      page.waitForURL((url) => url.pathname === "/account/"),
      page.getByRole("button", { name: "Войти" }).click(),
    ]);
    await expect(page.locator("body")).toContainText(seed.recovery_reader.username);
  } finally {
    await context.close();
  }
});

test("exact error page texts and inline 503 during dependency outages", async ({ browser }) => {
  const seed = loadSeed();
  const context = await browser.newContext({ ignoreHTTPSErrors: true });
  try {
    const page = await context.newPage();

    const notFound = await page.goto("/missing-page/");
    expect(notFound?.status()).toBe(404);
    await expect(page.getByRole("heading", { name: "Страница не найдена" })).toBeVisible();
    await expect(page.locator("body")).toContainText(
      "Возможно, ссылка устарела или книга не найдена.",
    );
    await expect(page.getByRole("link", { name: "В каталог" })).toHaveAttribute("href", "/catalog/");

    const forbiddenContext = await browser.newContext({ ignoreHTTPSErrors: true });
    try {
      const forbiddenPage = await forbiddenContext.newPage();
      await loginAdmin(forbiddenPage, seed.librarian.username, QA_PASSWORD);
      const forbidden = await forbiddenPage.goto("/admin/accounts/user/");
      expect(forbidden?.status()).toBe(403);
      await expect(forbiddenPage.getByRole("heading", { name: "Доступ запрещён" })).toBeVisible();
      await expect(forbiddenPage.locator("body")).toContainText(
        "У вас нет прав для открытия этой страницы.",
      );
      await expect(
        forbiddenPage.getByRole("link", { name: "В каталог" }),
      ).toHaveAttribute("href", "/catalog/");
    } finally {
      await forbiddenContext.close();
    }

    const serverError = await page.goto("/__qa/boom/");
    expect(serverError?.status()).toBe(500);
    await expect(page.getByRole("heading", { name: "Ошибка на сервере" })).toBeVisible();
    await expect(page.locator("body")).toContainText(
      "Не удалось обработать запрос. Попробуйте обновить страницу чуть позже.",
    );
    await expect(page.getByRole("link", { name: "Повторить" })).toBeVisible();
    await expect(page.getByRole("link", { name: "В каталог" })).toBeVisible();

    await setDbFault(page, true);
    try {
      const unavailable = await page.goto(`/catalog/${seed.catalog.alpha_book.id}/`);
      expect(unavailable?.status()).toBe(503);
      await expect(
        page.getByRole("heading", { name: "Сервис временно недоступен" }),
      ).toBeVisible();
      await expect(page.locator("body")).toContainText(
        "Сервис ненадолго недоступен. Попробуйте ещё раз через несколько минут.",
      );
      await expect(page.getByRole("link", { name: "Повторить" })).toBeVisible();
      await expect(page.getByRole("link", { name: "В каталог" })).toBeVisible();
    } finally {
      await setDbFault(page, false);
    }
    const healthy = await page.request.get(`${QA_BASE_URL}/healthz`);
    expect(healthy.status()).toBe(200);

    await setValkeyFault(page, true);
    try {
      const catalogOk = await page.request.get(`${QA_BASE_URL}/catalog/`);
      expect(catalogOk.status()).toBe(200);
      await page.goto("/auth/login/");
      await page.locator("#id_username").fill(seed.logout_reader.username);
      await page.locator("#id_password").fill(QA_PASSWORD);
      const [response] = await Promise.all([
        page.waitForResponse(
          (candidate) =>
            candidate.request().method() === "POST" &&
            new URL(candidate.url()).pathname === "/auth/login/",
        ),
        page.getByRole("button", { name: "Войти" }).click(),
      ]);
      expect(response.status()).toBe(503);
      await expect(page.locator("body")).toContainText(
        "Сервис временно недоступен. Попробуйте ещё раз.",
      );
    } finally {
      await setValkeyFault(page, false);
    }
  } finally {
    await context.close();
  }
});

test("forced logout after Admin deactivation shows neutral ADR-0019 flash", async ({ browser }) => {
  const seed = loadSeed();
  const run = randomSuffix();
  const readerUsername = `qa_e2e_deact_${run}`;
  const readerPassword = "qa-e2e-deactivate-password-2026";
  const readerContext = await browser.newContext({ ignoreHTTPSErrors: true });
  const adminContext = await browser.newContext({ ignoreHTTPSErrors: true });
  try {
    const readerPage: Page = await readerContext.newPage();
    const adminPage: Page = await adminContext.newPage();

    // Register a fresh reader so this spec is idempotent across runs.
    await readerPage.goto("/auth/register/");
    await readerPage.locator("#id_username").fill(readerUsername);
    await readerPage.locator("#id_last_name").fill("Деактивируемый");
    await readerPage.locator("#id_first_name").fill("Читатель");
    await readerPage.locator("#id_patronymic").fill("");
    await readerPage.locator("#id_faculty").fill("QA");
    await readerPage.locator("#id_group").fill("QA-1");
    await readerPage.locator("#id_password").fill(readerPassword);
    await readerPage.locator("#id_confirm_password").fill(readerPassword);
    await Promise.all([
      readerPage.waitForURL((url) => url.pathname === "/auth/login/"),
      readerPage.getByRole("button", { name: "Зарегистрироваться" }).click(),
    ]);
    await loginReader(readerPage, readerUsername, readerPassword);

    await loginAdmin(adminPage, seed.admin.username, QA_PASSWORD);
    const userId = await findAdminChangeId(adminPage, "/admin/accounts/user/", readerUsername);
    await adminPage.goto(`/admin/accounts/user/${userId}/deactivate/`);
    await adminPage.locator('input[name="confirm"]').check();
    await Promise.all([
      adminPage.waitForURL((url) =>
        url.pathname === `/admin/accounts/user/${userId}/change/`,
      ),
      adminPage.locator('form[action$="/deactivate/"] button[type="submit"]').click(),
    ]);

    await readerPage.goto("/account/");
    await expect(readerPage).toHaveURL(/\/auth\/login\/$/);
    await expect(readerPage.locator("body")).toContainText("Сессия завершена. Войдите снова.");
  } finally {
    await Promise.all([readerContext.close(), adminContext.close()]);
  }
});
