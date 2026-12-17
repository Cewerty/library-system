from __future__ import annotations

from zoneinfo import ZoneInfo

# Confirmed club time zone (ADR-0007 Q8.3). The same literal is fixed in the
# PostgreSQL CHECK constraint in circulation.models / the migration.
CLUB_TIME_ZONE = "Asia/Yekaterinburg"
CLUB_TZ = ZoneInfo(CLUB_TIME_ZONE)
