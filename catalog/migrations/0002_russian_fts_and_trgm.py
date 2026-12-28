from __future__ import annotations

from django.contrib.postgres.operations import TrigramExtension
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0001_initial"),
    ]

    operations = [
        TrigramExtension(),
        migrations.RunSQL(
            sql=(
                "CREATE INDEX IF NOT EXISTS catalog_book_title_fts_idx "
                "ON catalog_book USING GIN (to_tsvector('russian', title));"
            ),
            reverse_sql="DROP INDEX IF EXISTS catalog_book_title_fts_idx;",
        ),
        migrations.RunSQL(
            sql=(
                "CREATE INDEX IF NOT EXISTS catalog_author_name_fts_idx "
                "ON catalog_author USING GIN (to_tsvector('russian', name));"
            ),
            reverse_sql="DROP INDEX IF EXISTS catalog_author_name_fts_idx;",
        ),
        migrations.RunSQL(
            sql=(
                "CREATE INDEX IF NOT EXISTS catalog_book_title_trgm_idx "
                "ON catalog_book USING GIN (title gin_trgm_ops);"
            ),
            reverse_sql="DROP INDEX IF EXISTS catalog_book_title_trgm_idx;",
        ),
        migrations.RunSQL(
            sql=(
                "CREATE INDEX IF NOT EXISTS catalog_author_name_trgm_idx "
                "ON catalog_author USING GIN (name gin_trgm_ops);"
            ),
            reverse_sql="DROP INDEX IF EXISTS catalog_author_name_trgm_idx;",
        ),
    ]
