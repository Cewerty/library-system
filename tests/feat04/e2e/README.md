# FEAT-04 HTTPS browser harness (manual local evidence)

This is a **manual local harness** for the FEAT-04 Admin/browser scenario; it is not
registered in `playwright.config.ts`, `justfile` or CI. `just playwright` still runs the
FND-04 smoke only.

It starts the real Django WSGI application over HTTPS with a self-signed test certificate,
uses the isolated worktree dev database (`config.settings.dev`, synthetic records with a
unique suffix per run) and replaces only the Valkey rate limiter with the existing
`FakeRateLimiter` (Valkey/Docker are unavailable on this Windows host). It never runs in
production.

Run from the integration worktree after `npm ci`, `uv sync --locked`, frontend build and
`manage.py migrate`:

```powershell
$env:PLAYWRIGHT_EXECUTABLE_PATH = "C:\Program Files\Google\Chrome\Application\chrome.exe"
node tests/feat04/e2e/admin_scenario.cjs
```

On Linux CI the scenario would need a dedicated isolated test DB/Valkey harness and a
Chromium install; QA-01/INT-01 remains responsible for that CI evidence.
