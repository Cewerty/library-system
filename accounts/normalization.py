from __future__ import annotations


def normalize_username(value: str) -> str:
    """Canonical username key used by identity lookup and rate-limit counters.

    The stored username keeps its original case (trimmed), while comparisons
    and counters use lowercase, matching PostgreSQL Lower(username) for the
    supported usernames. Casefold is intentionally not used (decision FND-03).
    """

    return value.strip().lower()
