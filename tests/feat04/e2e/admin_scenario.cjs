const { chromium } = require("playwright");
const { spawn, spawnSync } = require("child_process");
const fs = require("fs");
const https = require("https");
const os = require("os");
const path = require("path");

const ROOT = path.resolve(__dirname, "..", "..", "..");
const PORT = Number(process.env.FEAT04_E2E_PORT || "18444");
const TEMP = fs.mkdtempSync(path.join(os.tmpdir(), "feat04-e2e-"));
const CERT = path.join(TEMP, "cert.pem");
const KEY = path.join(TEMP, "key.pem");
const SEED = path.join(TEMP, "seed.json");

function fail(message) {
  console.error("E2E FAILURE:", message);
  process.exitCode = 1;
}
function assert(condition, message) {
  if (!condition) throw new Error(message);
}
function waitForReady(attempts = 120) {
  return new Promise((resolve, reject) => {
    let count = 0;
    const tick = () => {
      count += 1;
      const request = https.get(
        { host: "127.0.0.1", port: PORT, path: "/admin/login/", rejectUnauthorized: false },
        (response) => {
          response.resume();
          if (response.statusCode === 200) resolve();
          else retry();
        },
      );
      request.on("error", retry);
      request.setTimeout(1000, () => {
        request.destroy();
        retry();
      });
    };
    const retry = () => {
      if (count >= attempts) reject(new Error("HTTPS harness did not become ready"));
      else setTimeout(tick, 250);
    };
    tick();
  });
}

(async () => {
  spawnSync(process.execPath, [path.join(__dirname, "gen_cert.cjs"), CERT, KEY], {
    stdio: "inherit",
  });
  const python =
    process.env.PYTHON ||
    path.join(ROOT, ".venv", process.platform === "win32" ? "Scripts" : "bin", process.platform === "win32" ? "python.exe" : "python");
  const server = spawn(python, [path.join(__dirname, "https_admin_server.py")], {
    cwd: ROOT,
    env: {
      ...process.env,
      FEAT04_E2E_PORT: String(PORT),
      FEAT04_E2E_CERT: CERT,
      FEAT04_E2E_KEY: KEY,
      FEAT04_E2E_SEED_FILE: SEED,
    },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let serverLog = "";
  server.stdout.on("data", (chunk) => { serverLog += chunk.toString(); });
  server.stderr.on("data", (chunk) => { serverLog += chunk.toString(); });
  let browser;
  try {
    await waitForReady();
    const seed = JSON.parse(fs.readFileSync(SEED, "utf8"));
    const executablePath =
      process.env.PLAYWRIGHT_EXECUTABLE_PATH ||
      (process.platform === "win32"
        ? "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"
        : undefined);
    browser = await chromium.launch({
      ...(executablePath ? { executablePath } : {}),
      headless: true,
    });
    const context = await browser.newContext({
      ignoreHTTPSErrors: true,
      viewport: { width: 1280, height: 900 },
    });
    const page = await context.newPage();
    const base = `https://127.0.0.1:${PORT}`;

    // 1. Unauthenticated admin access goes to the isolated staff login.
    const loginResponse = await page.goto(`${base}/admin/`, { waitUntil: "networkidle" });
    assert(loginResponse && loginResponse.status() === 200, "admin login page must render");
    assert(new URL(page.url()).pathname === "/admin/login/", `expected /admin/login/, got ${page.url()}`);
    assert((await page.locator('form[method="post"] input[name="username"]').count()) === 1, "username field missing");
    assert((await page.locator('form[method="post"] input[name="password"]').count()) === 1, "password field missing");

    // 2. Real browser login via Identity Port -> staff session cookie contract.
    await page.locator('input[name="username"]').fill(seed.admin_username);
    await page.locator('input[name="password"]').fill(seed.password);
    await Promise.all([
      page.waitForURL((url) => url.pathname === "/admin/"),
      page.locator('form button[type="submit"]').click(),
    ]);
    const cookies = await context.cookies();
    const session = cookies.find((cookie) => cookie.name === "__Secure-library_admin_session");
    assert(session, "admin session cookie missing");
    assert(session.path === "/admin/", `cookie path ${session.path}`);
    assert(session.secure === true, "admin cookie must be Secure");
    assert(session.httpOnly === true, "admin cookie must be HttpOnly");
    assert(session.sameSite === "Lax", `admin cookie SameSite ${session.sameSite}`);
    assert(session.domain === "127.0.0.1", `admin cookie domain ${session.domain}`);
    assert(session.expires > Date.now() / 1000 + 7 * 3600, "rolling 8h expiry expected");
    assert(!cookies.some((cookie) => cookie.name === "__Host-library_access"), "admin login must not issue JWT access");
    assert(!cookies.some((cookie) => cookie.name === "__Secure-library_refresh"), "admin login must not issue JWT refresh");

    // 3. Staff session does not authenticate JWT routes.
    await page.goto(`${base}/account/`, { waitUntil: "networkidle" });
    assert(new URL(page.url()).pathname === "/auth/login/", "staff session must not open /account/");

    // 4. Catalog changelist and change form render through protected Admin.
    const bookList = await page.goto(`${base}/admin/catalog/book/`, { waitUntil: "networkidle" });
    assert(bookList && bookList.status() === 200, "book changelist must be 200");
    assert((await page.content()).includes(seed.book_title), "seeded book missing in changelist");
    const bookChange = await page.goto(`${base}/admin/catalog/book/${seed.book_id}/change/`, {
      waitUntil: "networkidle",
    });
    assert(bookChange && bookChange.status() === 200, "book change form must be 200");
    assert((await page.locator(`form[action$="/archive/"]`).count()) === 1, "archive form missing");
    assert((await page.locator(`a[href$="/delete/"]`).count()) === 0, "delete link must be absent for catalog");

    // 5. Issue form: default due date +14 club days, real POST.
    const issuePage = await page.goto(`${base}/admin/circulation/loan/issue/`, {
      waitUntil: "networkidle",
    });
    assert(issuePage && issuePage.status() === 200, "issue form must be 200");
    assert(
      (await page.locator('input[name="due_date"]').inputValue()) === seed.due_date,
      "default due date must be +14 club days",
    );
    assert((await page.locator("label[for]").count()) >= 3, "issue form labels missing");
    await page.locator('input[name="reader_username"]').fill(seed.reader_username);
    await page.locator('select[name="copy"]').selectOption(String(seed.copy1_id));
    await Promise.all([
      page.waitForURL((url) => /\/admin\/circulation\/loan\/\d+\/change\/$/.test(url.pathname)),
      page.locator("form.circ-form button[type='submit']").click(),
    ]);
    assert((await page.content()).includes(seed.inventory1), "loan change page must show issued copy");
    const loanIdMatch = new URL(page.url()).pathname.match(/\/admin\/circulation\/loan\/(\d+)\/change\//);
    assert(loanIdMatch && loanIdMatch[1], `unexpected loan URL ${page.url()}`);
    const loanId = loanIdMatch[1];

    // Availability 2 -> 1 on public catalog (admin cookie is scoped to /admin/).
    await page.goto(`${base}/catalog/${seed.book_id}/`, { waitUntil: "networkidle" });
    assert((await page.content()).includes("Доступно: 1"), "availability must drop to 1");

    // 6. Return with OK via real browser POST and hidden idempotency key.
    const returnPage = await page.goto(`${base}/admin/circulation/loan/return/${loanId}/`, {
      waitUntil: "networkidle",
    });
    assert(returnPage && returnPage.status() === 200, "return form must be 200");
    const key = await page.locator('input[name="idempotency_key"]').inputValue();
    assert(/^[0-9a-f-]{36}$/i.test(key), "idempotency hidden UUID missing");
    await Promise.all([
      page.waitForURL((url) => url.pathname === `/admin/circulation/loan/${loanId}/change/`),
      page.locator("form.circ-form button[type='submit']").click(),
    ]);
    await page.goto(`${base}/catalog/${seed.book_id}/`, { waitUntil: "networkidle" });
    assert((await page.content()).includes("Доступно: 2"), "availability must return to 2");

    // 7. Audit journal visible to admin.
    const auditPage = await page.goto(`${base}/admin/audit/auditevent/`, {
      waitUntil: "networkidle",
    });
    assert(auditPage && auditPage.status() === 200, "audit changelist must be 200");
    const auditHtml = await page.content();
    assert(auditHtml.includes("loan.issued"), "loan.issued missing in audit");
    assert(auditHtml.includes("loan.returned"), "loan.returned missing in audit");

    // 8. CSRF rejection on a direct POST without token (real browser context).
    const csrfRejected = await page.request.post(`${base}/admin/circulation/loan/issue/`, {
      form: {
        reader_username: seed.reader_username,
        copy: String(seed.copy2_id),
        due_date: seed.due_date,
      },
    });
    assert(csrfRejected.status() === 403, `CSRF-less POST expected 403, got ${csrfRejected.status()}`);

    // 9. Narrow viewport / responsive admin issue screen, labels and focus.
    await page.setViewportSize({ width: 390, height: 900 });
    await page.goto(`${base}/admin/circulation/loan/issue/`, { waitUntil: "networkidle" });
    const overflow = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      clientWidth: document.documentElement.clientWidth,
    }));
    assert(overflow.scrollWidth <= overflow.clientWidth + 1, `horizontal overflow ${JSON.stringify(overflow)}`);
    await page.locator('input[name="reader_username"]').focus();
    const focusOutline = await page.locator('input[name="reader_username"]').evaluate((el) => getComputedStyle(el).outlineStyle);
    assert(focusOutline !== "none" || (await page.locator('input[name="reader_username"]').evaluate((el) => getComputedStyle(el).boxShadow)) !== "none", "visible focus expected");

    console.log(JSON.stringify({
      ok: true,
      cookie: { name: session.name, path: session.path, secure: session.secure, httpOnly: session.httpOnly, sameSite: session.sameSite, domain: session.domain },
      availability: "2 -> 1 -> 2",
      loan_id: Number(loanId),
      audit_events: ["loan.issued", "loan.returned"],
      csrf_less_post_status: csrfRejected.status(),
      narrow_viewport: overflow,
    }, null, 2));
  } catch (error) {
    fail(error && error.stack ? error.stack : String(error));
    console.error("SERVER LOG:\n" + serverLog);
    process.exitCode = 1;
  } finally {
    if (browser) await browser.close().catch(() => {});
    server.kill();
  }
})();
