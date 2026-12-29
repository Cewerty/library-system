import { expect } from "@playwright/test";
import type { Page } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

export interface QaSeed {
  suffix: string;
  password: string;
  admin: { username: string };
  librarian: { username: string };
  r2_reader: { username: string };
  logout_reader: { username: string };
  deactivate_reader: { username: string };
  recovery_reader: { username: string; old_password: string; code: string };
  double_reader: { username: string };
  catalog: {
    active_category: { id: number; name: string };
    archived_category: { id: number; name: string };
    active_author: { id: number; name: string };
    archived_author: { id: number; name: string };
    old_book: { id: number; title: string };
    alpha_book: { id: number; title: string };
    beta_book: { id: number; title: string };
    double_book: {
      id: number;
      title: string;
      copies: Array<{ id: number; inventory_number: string }>;
    };
  };
}

export const QA_PORT = process.env.QA_E2E_PORT ?? "18443";
export const QA_BASE_URL = `https://127.0.0.1:${QA_PORT}`;
export const QA_PASSWORD = "qa-e2e-password-2026";
export const QA_RECOVERY_NEW_PASSWORD = "qa-recovered-e2e-2026";

export function loadSeed(): QaSeed {
  const seedFile =
    process.env.QA_E2E_SEED_FILE ??
    path.resolve("test-results", `qa-e2e-seed-${QA_PORT}.json`);
  const parsed: unknown = JSON.parse(fs.readFileSync(seedFile, "utf8"));
  return parsed as QaSeed;
}

export function randomSuffix(): string {
  return `${Date.now().toString(36)}${Math.floor(Math.random() * 1_000_000)
    .toString(36)
    .padStart(4, "0")}`;
}

export async function registerReader(
  page: Page,
  username: string,
  password: string,
): Promise<void> {
  await page.goto("/auth/register/");
  await page.locator("#id_username").fill(username);
  await page.locator("#id_last_name").fill("Приёмочный");
  await page.locator("#id_first_name").fill("Читатель");
  await page.locator("#id_patronymic").fill("");
  await page.locator("#id_faculty").fill("QA Faculty");
  await page.locator("#id_group").fill("QA-1");
  await page.locator("#id_password").fill(password);
  await page.locator("#id_confirm_password").fill(password);
  await Promise.all([
    page.waitForURL((url) => url.pathname === "/auth/login/"),
    page.locator('button[type="submit"]').click(),
  ]);
  await expect(page.locator("body")).toContainText("Аккаунт создан. Теперь войдите.");
}

export async function loginReader(
  page: Page,
  username: string,
  password: string,
): Promise<void> {
  await page.goto("/auth/login/");
  await page.locator("#id_username").fill(username);
  await page.locator("#id_password").fill(password);
  await Promise.all([
    page.waitForURL((url) => url.pathname === "/account/"),
    page.locator('button[type="submit"]').click(),
  ]);
}

export async function loginAdmin(
  page: Page,
  username: string,
  password: string,
): Promise<void> {
  await page.goto("/admin/login/");
  await page.locator('input[name="username"]').fill(username);
  await page.locator('input[name="password"]').fill(password);
  await Promise.all([
    page.waitForURL((url) => url.pathname === "/admin/"),
    page.locator('form#login-form button[type="submit"]').click(),
  ]);
}

export async function findAdminChangeId(
  page: Page,
  basePath: string,
  query: string,
): Promise<string> {
  await page.goto(`${basePath}?q=${encodeURIComponent(query)}`);
  const link = page.locator(`a[href*="${basePath}"][href*="/change/"]`).first();
  await expect(link).toBeVisible();
  const href = await link.getAttribute("href");
  if (!href) throw new Error(`Missing change link for ${basePath}?q=${query}`);
  const escaped = basePath.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = new RegExp(`${escaped}(\\d+)/change/`).exec(href);
  if (!match || !match[1]) throw new Error(`Unexpected change link: ${href}`);
  return match[1];
}

export async function selectFilteredAuthor(page: Page, authorId: number): Promise<void> {
  await page.evaluate((rawId) => {
    const from = document.querySelector<HTMLSelectElement>("#id_authors_from");
    const to = document.querySelector<HTMLSelectElement>("#id_authors_to");
    const option = from?.querySelector<HTMLOptionElement>(`option[value="${rawId}"]`);
    if (option && to) {
      option.selected = true;
      to.appendChild(option);
      to.dispatchEvent(new Event("change", { bubbles: true }));
    }
  }, String(authorId));
}

export async function setClock(page: Page, iso: string): Promise<void> {
  const response = await page.request.post(
    `${QA_BASE_URL}/__qa/clock?iso=${encodeURIComponent(iso)}`,
  );
  expect(response.ok()).toBeTruthy();
  const payload: unknown = await response.json();
  expect(payload).toMatchObject({ now: iso });
}

export async function setDbFault(page: Page, enabled: boolean): Promise<void> {
  const response = await page.request.post(
    `${QA_BASE_URL}/__qa/faults/db?enabled=${enabled ? "1" : "0"}`,
  );
  expect(response.ok()).toBeTruthy();
}

export async function setValkeyFault(page: Page, enabled: boolean): Promise<void> {
  const response = await page.request.post(
    `${QA_BASE_URL}/__qa/faults/valkey?enabled=${enabled ? "1" : "0"}`,
  );
  expect(response.ok()).toBeTruthy();
}

export async function assertNoBrowserTokenLeak(page: Page): Promise<void> {
  const storage = await page.evaluate(() => ({
    cookie: document.cookie,
    local: Object.entries(localStorage),
    session: Object.entries(sessionStorage),
  }));
  expect(storage.cookie).not.toContain("__Host-library_access");
  expect(storage.cookie).not.toContain("__Secure-library_refresh");
  expect(storage.cookie).not.toContain("__Secure-library_admin_session");
  const serialized = JSON.stringify([storage.local, storage.session]);
  expect(serialized).not.toMatch(/eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+/);
  expect(serialized).not.toContain("__Host-library_access");
  expect(serialized).not.toContain("__Secure-library_refresh");
  expect(serialized).not.toContain("__Secure-library_admin_session");
}

export async function auditRowCount(
  page: Page,
  params: Record<string, string>,
): Promise<number> {
  const query = new URLSearchParams(params).toString();
  await page.goto(`/admin/audit/auditevent/?${query}`);
  return page.locator("tbody tr.data-row").count();
}
