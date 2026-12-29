import { expect, test } from "@playwright/test";
import type { Page, Request } from "@playwright/test";

const VALID_FORM = {
  username: "new_reader",
  last_name: "Соколова",
  first_name: "Анна",
  patronymic: "Ивановна",
  faculty: "Прикладная математика",
  group: "ПМ-24-1",
  password: "новый пароль 2026",
  confirm_password: "новый пароль 2026",
};

async function gotoReference(page: Page): Promise<void> {
  await page.goto("/ui/reference/");
  await page.waitForFunction(
    () =>
      document.querySelector("#reference-form-region")?.getAttribute("data-form-feedback-connected") ===
      "true",
  );
}

async function fillReferenceForm(page: Page, values: Partial<typeof VALID_FORM>): Promise<void> {
  const data = { ...VALID_FORM, ...values };
  await page.locator("#id_username").fill(data.username);
  await page.locator("#id_last_name").fill(data.last_name);
  await page.locator("#id_first_name").fill(data.first_name);
  await page.locator("#id_patronymic").fill(data.patronymic);
  await page.locator("#id_faculty").fill(data.faculty);
  await page.locator("#id_group").fill(data.group);
  await page.locator("#id_password").fill(data.password);
  await page.locator("#id_confirm_password").fill(data.confirm_password);
}

async function noHorizontalOverflow(page: Page): Promise<{ scrollWidth: number; clientWidth: number }> {
  return page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }));
}

test.describe("FND-04 UI smoke", () => {
  test("base layout, Vite manifest assets, CSS components and skip-link", async ({ page }) => {
    await gotoReference(page);

    await expect(page).toHaveTitle(/UI-эталон/);
    await expect(page.locator('link[rel="stylesheet"]')).toHaveCount(1);
    await expect(page.locator('link[rel="stylesheet"]')).toHaveAttribute(
      "href",
      /\/static\/dist\/assets\/main-.*\.css$/,
    );
    await expect(page.locator('script[type="module"]')).toHaveAttribute(
      "src",
      /\/static\/dist\/assets\/main-.*\.js$/,
    );
    await expect(page.locator('meta[name="csrf-token"]')).not.toHaveAttribute("content", "");
    await expect(page.locator('form[aria-label="Эталонная форма UI"] input[name="csrfmiddlewaretoken"]')).toHaveCount(1);
    await expect(page.locator("#reference-form-region")).toHaveAttribute(
      "data-form-feedback-connected",
      "true",
    );
    await expect(page.locator('a[href="/auth/login/"]')).toBeVisible();
    await expect(page.locator('a[href="/auth/register/"]')).toBeVisible();
    await expect(page.locator("#logout-form")).toHaveCount(0);

    const cssHref = await page.locator('link[rel="stylesheet"]').getAttribute("href");
    expect(cssHref).not.toBeNull();
    const cssResponse = await page.request.get(cssHref ?? "");
    expect(cssResponse.ok()).toBe(true);
    const css = await cssResponse.text();
    expect(css).toContain(".btn");
    expect(css).toContain(".input");
    expect(css).toContain(".field-invalid");
    expect(css).toContain(".htmx-indicator");
    expect(css).toContain(".border-gray-300");
    expect(css).toContain(".text-gray-700");

    const primaryBackground = await page
      .locator('button[type="submit"]')
      .first()
      .evaluate((element) => getComputedStyle(element).backgroundColor);
    expect(primaryBackground).not.toBe("rgba(0, 0, 0, 0)");

    await page.keyboard.press("Tab");
    const focusedText = await page.evaluate(() => document.activeElement?.textContent ?? "");
    expect(focusedText).toContain("Перейти к содержанию");
  });

  test("ordinary submit shows server errors, focuses summary and clears secrets", async ({
    page,
  }) => {
    await gotoReference(page);
    await fillReferenceForm(page, {
      username: "demo_reader",
      password: "новый пароль 2026",
      confirm_password: "другой пароль 2026",
    });
    const [response] = await Promise.all([
      page.waitForResponse(
        (candidate) =>
          candidate.request().method() === "POST" &&
          new URL(candidate.url()).pathname === "/ui/reference/",
      ),
      page.getByRole("button", { name: "Отправить форму" }).click(),
    ]);
    expect(response.status()).toBe(200);
    await page.waitForFunction(
      () =>
        document.querySelector("#reference-form-region")?.getAttribute("data-form-feedback-connected") ===
        "true",
    );

    const summary = page.locator("#reference-form-errors");
    await expect(summary).toBeVisible();
    await expect(summary).toBeFocused();
    await expect(summary).toHaveAttribute("role", "alert");
    await expect(page.locator(".errorlist")).not.toHaveCount(0);
    await expect(summary).toContainText("Это имя пользователя уже занято.");
    await expect(summary).toContainText("Пароли не совпадают.");
    await expect(page.locator("#id_username-error")).toContainText(
      "Это имя пользователя уже занято.",
    );
    await expect(page.locator("#id_confirm_password-error")).toContainText("Пароли не совпадают.");

    await expect(page.locator("#id_username")).toHaveValue("demo_reader");
    await expect(page.locator("#id_last_name")).toHaveValue("Соколова");
    await expect(page.locator("#id_first_name")).toHaveValue("Анна");
    await expect(page.locator("#id_faculty")).toHaveValue("Прикладная математика");
    await expect(page.locator("#id_group")).toHaveValue("ПМ-24-1");
    await expect(page.locator("#id_password")).toHaveValue("");
    await expect(page.locator("#id_confirm_password")).toHaveValue("");
    await expect(page.locator("#id_username")).toHaveAttribute("aria-invalid", "true");
    await expect(page.locator("#id_username")).toHaveAttribute(
      "aria-describedby",
      "id_username-error",
    );
    await expect(page.locator("#id_username-error")).toBeVisible();
    await expect(page.locator('input[name="csrfmiddlewaretoken"]')).toHaveCount(1);
    await expect(page.locator("#ui-live-region")).toContainText("Форма не отправлена");
  });

  test("valid ordinary submit succeeds and invalid CSRF POST is rejected", async ({
    page,
  }) => {
    await gotoReference(page);
    await fillReferenceForm(page, {});
    const [response] = await Promise.all([
      page.waitForResponse(
        (candidate) =>
          candidate.request().method() === "POST" &&
          new URL(candidate.url()).pathname === "/ui/reference/",
      ),
      page.getByRole("button", { name: "Отправить форму" }).click(),
    ]);
    expect(response.status()).toBe(200);
    await page.waitForFunction(
      () =>
        document.querySelector("#reference-form-region")?.getAttribute("data-form-feedback-connected") ===
        "true",
    );
    const success = page.locator("#reference-form-success");
    await expect(success).toBeVisible();
    await expect(success).toBeFocused();
    await expect(success).toContainText("Форма успешно отправлена");

    const rejected = await page.request.post("/ui/reference/", {
      form: {
        username: "csrf_reader",
        last_name: "Соколова",
        first_name: "Анна",
        patronymic: "",
        faculty: "Прикладная математика",
        group: "ПМ-24-1",
        password: "новый пароль 2026",
        confirm_password: "новый пароль 2026",
      },
    });
    expect(rejected.status()).toBe(403);
    const body = await rejected.text();
    expect(body).toContain("Доступ запрещён");
    expect(body).not.toContain("Traceback");
    expect(body).not.toContain("CSRF verification failed");
  });

  test("HTMX swap sends X-CSRFToken header, shows loading, focuses errors and survives repeated swaps", async ({
    page,
  }) => {
    await gotoReference(page);
    await page.evaluate(() => {
      (window as typeof window & { __uiMarker?: string }).__uiMarker = "alive";
    });

    const postRequests: Array<{ headers: Record<string, string>; postData: string | null }> = [];
    page.on("request", (request: Request) => {
      if (request.method() === "POST" && new URL(request.url()).pathname === "/ui/reference/") {
        postRequests.push({ headers: request.headers(), postData: request.postData() });
      }
    });

    let delayNextHtmxPost = true;
    await page.route("**/ui/reference/", async (route) => {
      if (
        delayNextHtmxPost &&
        route.request().method() === "POST" &&
        route.request().headers()["hx-request"] === "true"
      ) {
        delayNextHtmxPost = false;
        await new Promise((resolve) => setTimeout(resolve, 350));
      }
      await route.continue();
    });

    await page.evaluate(() => {
      document
        .querySelectorAll('input[name="csrfmiddlewaretoken"]')
        .forEach((element) => element.remove());
    });
    await fillReferenceForm(page, {
      username: "demo_reader",
      password: "short",
      confirm_password: "short",
    });
    const submit = page.locator('#reference-form-region [data-form-feedback-target="submit"]');
    await submit.click();
    await expect(page.locator("#reference-form-indicator")).toBeVisible();
    await expect(page.locator("#reference-form-region")).toHaveAttribute("aria-busy", "true");
    await expect(submit).toHaveText("Отправляем…");
    await expect(submit).toBeDisabled();
    await page.evaluate(() => {
      const form = document.querySelector<HTMLFormElement>("#reference-form-region form");
      form?.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });
    await expect(page.locator("#reference-form-errors")).toBeVisible({ timeout: 5000 });
    await expect(page.locator("#reference-form-errors")).toBeFocused();
    expect(await page.evaluate(() => (window as typeof window & { __uiMarker?: string }).__uiMarker)).toBe(
      "alive",
    );
    expect(postRequests).toHaveLength(1);
    const csrfHeader = postRequests[0]?.headers["x-csrftoken"] ?? "";
    expect(csrfHeader.length).toBeGreaterThan(10);
    expect(postRequests[0]?.postData ?? "").not.toContain("csrfmiddlewaretoken");

    await expect(page.locator("#id_username")).toHaveValue("demo_reader");
    await expect(page.locator("#id_password")).toHaveValue("");

    for (let attempt = 0; attempt < 2; attempt += 1) {
      await page.locator("#id_password").fill("short");
      await page.locator("#id_confirm_password").fill("short");
      await page.getByRole("button", { name: "Отправить форму" }).click();
      await expect(page.locator("#reference-form-errors")).toBeFocused({ timeout: 5000 });
      expect(postRequests).toHaveLength(2 + attempt);
      expect(
        await page.evaluate(() => (window as typeof window & { __uiMarker?: string }).__uiMarker),
      ).toBe("alive");
      await expect(page.locator("#reference-form-region")).toHaveCount(1);
      await expect(page.locator("#reference-form-region")).toHaveAttribute(
        "data-form-feedback-connected",
        "true",
      );
    }

    await page.locator("#id_username").fill("new_reader");
    await page.locator("#id_password").fill("новый пароль 2026");
    await page.locator("#id_confirm_password").fill("новый пароль 2026");
    await page.getByRole("button", { name: "Отправить форму" }).click();
    const success = page.locator("#reference-form-success");
    await expect(success).toBeVisible({ timeout: 5000 });
    await expect(success).toBeFocused();
    await expect(success).toContainText("Форма успешно отправлена");
    expect(postRequests).toHaveLength(4);
    expect(
      await page.evaluate(() => (window as typeof window & { __uiMarker?: string }).__uiMarker),
    ).toBe("alive");
    await expect(page.locator("#ui-live-region")).toContainText("Форма успешно отправлена");
  });

  test("HTMX GET panel supports push-url, loading, empty and error retry without auto-repeat", async ({
    page,
  }) => {
    await gotoReference(page);
    await page.evaluate(() => {
      (window as typeof window & { __uiMarker?: string }).__uiMarker = "alive";
    });
    const panelRequests: string[] = [];
    page.on("request", (request: Request) => {
      if (
        request.method() === "GET" &&
        new URL(request.url()).pathname === "/ui/reference/panel/"
      ) {
        panelRequests.push(request.url());
      }
    });
    let delayNextPanelGet = true;
    await page.route(/\/ui\/reference\/panel\//, async (route) => {
      if (delayNextPanelGet && route.request().headers()["hx-request"] === "true") {
        delayNextPanelGet = false;
        await new Promise((resolve) => setTimeout(resolve, 300));
      }
      await route.continue();
    });

    await page.locator("#reference-panel-q").fill("алгоритм");
    const showButton = page.locator("#reference-panel-form button[type=submit]");
    await showButton.click();
    await expect(page.locator("#reference-panel-indicator")).toBeVisible();
    await expect(showButton).toBeDisabled();
    await expect(page.locator("#reference-panel-result")).toBeVisible({ timeout: 5000 });
    await expect(page.locator("#reference-panel-result")).toContainText("Результаты демо-панели");
    await expect(page.locator("#reference-panel-result")).toBeFocused();
    expect(new URL(page.url()).searchParams.get("q")).toBe("алгоритм");
    expect(
      await page.evaluate(() => (window as typeof window & { __uiMarker?: string }).__uiMarker),
    ).toBe("alive");
    expect(panelRequests).toHaveLength(1);

    await page.locator("#reference-panel-q").fill("empty");
    await page.locator("#reference-panel-form button[type=submit]").click();
    await expect(page.locator("#reference-panel-result")).toContainText("Ничего не найдено");
    expect(new URL(page.url()).searchParams.get("q")).toBe("empty");
    expect(panelRequests).toHaveLength(2);

    await page.locator("#reference-panel-q").fill("error");
    await page.locator("#reference-panel-form button[type=submit]").click();
    const errorAlert = page.locator("#reference-panel-error");
    await expect(errorAlert).toBeVisible();
    await expect(errorAlert).toBeFocused();
    await expect(errorAlert).toContainText("Не удалось загрузить панель");
    await expect(errorAlert.getByRole("button", { name: "Повторить" })).toBeVisible();
    expect(panelRequests).toHaveLength(3);
    await page.waitForTimeout(800);
    expect(panelRequests).toHaveLength(3);
    await errorAlert.getByRole("button", { name: "Повторить" }).click();
    await expect(page.locator("#reference-panel-error")).toBeVisible({ timeout: 5000 });
    expect(panelRequests).toHaveLength(4);
    await page.waitForTimeout(500);
    expect(panelRequests).toHaveLength(4);
  });

  test("responsive widths, long data, 200% zoom and error page", async ({ page }) => {
    for (const width of [390, 768, 1280]) {
      await page.setViewportSize({ width, height: 900 });
      await gotoReference(page);
      const overflow = await noHorizontalOverflow(page);
      expect(overflow.scrollWidth).toBeLessThanOrEqual(overflow.clientWidth + 1);
      const longBox = await page.locator("#ui-long-fixture").boundingBox();
      expect(longBox).not.toBeNull();
      if (longBox !== null) {
        expect(longBox.x).toBeGreaterThanOrEqual(0);
        expect(longBox.x + longBox.width).toBeLessThanOrEqual(width + 1);
      }
      const longWrap = await page.locator("#ui-long-fixture").evaluate((element) => ({
        scrollWidth: element.scrollWidth,
        clientWidth: element.clientWidth,
      }));
      expect(longWrap.scrollWidth).toBeLessThanOrEqual(longWrap.clientWidth + 1);
    }

    await page.setViewportSize({ width: 640, height: 900 });
    await gotoReference(page);
    const zoomReflow = await noHorizontalOverflow(page);
    expect(zoomReflow.scrollWidth).toBeLessThanOrEqual(zoomReflow.clientWidth + 1);

    await page.setViewportSize({ width: 1280, height: 900 });
    await gotoReference(page);
    const cssZoom = await page.evaluate(() => {
      document.documentElement.style.zoom = "2";
      const doc = document.documentElement;
      const result = {
        scrollWidth: doc.scrollWidth,
        clientWidth: doc.clientWidth,
      };
      doc.style.zoom = "";
      return result;
    });
    expect(cssZoom.scrollWidth).toBeLessThanOrEqual(cssZoom.clientWidth + 1);

    const response = await page.goto("/missing-page/");
    expect(response?.status()).toBe(404);
    await expect(page.getByRole("heading", { name: "Страница не найдена" })).toBeVisible();
    await expect(page.getByRole("link", { name: "В каталог" })).toBeVisible();
    await expect(page.locator("body")).not.toContainText("Traceback");
  });
});
