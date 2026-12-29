from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.core.management.base import BaseCommand, CommandParser
from django.db import transaction
from django.utils import timezone

from accounts.models import RecoveryCode, RefreshSession

GRACE_PERIOD = timedelta(hours=24)


class Command(BaseCommand):
    help = (
        "Delete expired auth state strictly older than now - 24h: RefreshSession "
        "by absolute_expires_at and RecoveryCode by expires_at (ADR-0011/0012)."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--now",
            dest="now",
            default=None,
            help="Optional ISO-8601 timestamp for deterministic verification.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        del args
        raw_now = options.get("now")
        now = timezone.now()
        if isinstance(raw_now, str) and raw_now:
            from django.utils.dateparse import parse_datetime

            parsed = parse_datetime(raw_now)
            if parsed is None:
                raise ValueError("--now must be a valid ISO-8601 datetime")
            now = parsed if timezone.is_aware(parsed) else timezone.make_aware(parsed)
        threshold = now - GRACE_PERIOD
        with transaction.atomic():
            deleted_sessions, _ = RefreshSession.objects.filter(
                absolute_expires_at__lt=threshold
            ).delete()
            deleted_codes, _ = RecoveryCode.objects.filter(expires_at__lt=threshold).delete()
        self.stdout.write(
            self.style.SUCCESS(
                "cleanup_auth_state: deleted "
                f"refresh_sessions={deleted_sessions} recovery_codes={deleted_codes} "
                f"threshold={threshold.isoformat()}"
            )
        )
