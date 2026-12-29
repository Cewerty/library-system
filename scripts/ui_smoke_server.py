"""Minimal WSGI server for the UI smoke page (no database or migration checks)."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from wsgiref.simple_server import make_server

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")

import django  # noqa: E402
from django.contrib.staticfiles.handlers import StaticFilesHandler  # noqa: E402
from django.core.wsgi import get_wsgi_application  # noqa: E402

django.setup()

application = StaticFilesHandler(get_wsgi_application())


def main() -> None:
    host = os.environ.get("UI_SMOKE_HOST", "127.0.0.1")
    port = int(os.environ.get("UI_SMOKE_PORT", "8765"))
    with make_server(host, port, application) as server:
        print(f"UI smoke server listening on http://{host}:{port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
