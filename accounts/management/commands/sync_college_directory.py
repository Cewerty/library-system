from __future__ import annotations

import json
import os
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from accounts.directory import (
    DEFAULT_API_BASE_URL,
    DEFAULT_TIMEOUT_SECONDS,
    CollegeDirectorySyncService,
    DirectorySyncError,
    TimetableSielomAdapter,
)


class Command(BaseCommand):
    help = "Sync college divisions and groups from the timetable API (ADR-0023)."

    def handle(self, *args: Any, **options: Any) -> None:
        del args, options
        base_url = os.environ.get("COLLEGE_DIRECTORY_API_BASE_URL", DEFAULT_API_BASE_URL).strip()
        raw_timeout = os.environ.get("COLLEGE_DIRECTORY_TIMEOUT_SECONDS", "").strip()
        timeout_seconds = DEFAULT_TIMEOUT_SECONDS
        if raw_timeout:
            try:
                timeout_seconds = max(1.0, float(raw_timeout))
            except ValueError as exc:
                raise CommandError(
                    f"Invalid COLLEGE_DIRECTORY_TIMEOUT_SECONDS: {raw_timeout!r}"
                ) from exc

        adapter = TimetableSielomAdapter(base_url=base_url, timeout_seconds=timeout_seconds)
        service = CollegeDirectorySyncService(adapter)
        try:
            result = service.sync()
        except DirectorySyncError as exc:
            payload = {
                "event": "sync_college_directory",
                "status": "failed",
                "error_type": type(exc).__name__,
                "error": str(exc),
            }
            self.stdout.write(json.dumps(payload, ensure_ascii=False))
            raise CommandError(str(exc)) from exc

        payload = {
            "event": "sync_college_directory",
            "status": "ok",
            "divisions_upserted": result.divisions_upserted,
            "divisions_deactivated": result.divisions_deactivated,
            "groups_upserted": result.groups_upserted,
            "groups_deactivated": result.groups_deactivated,
        }
        self.stdout.write(json.dumps(payload, ensure_ascii=False))
