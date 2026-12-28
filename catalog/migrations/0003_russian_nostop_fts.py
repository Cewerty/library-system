from __future__ import annotations

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0002_russian_fts_and_trgm"),
    ]

    operations = [
        migrations.RunSQL(
            sql="""
            DO $$
            BEGIN
                IF NOT EXISTS (
                    SELECT 1 FROM pg_ts_dict WHERE dictname = 'russian_stem_nostop'
                ) THEN
                    CREATE TEXT SEARCH DICTIONARY russian_stem_nostop (
                        TEMPLATE = pg_catalog.snowball,
                        Language = russian
                    );
                END IF;
                IF NOT EXISTS (
                    SELECT 1 FROM pg_ts_config WHERE cfgname = 'russian_nostop'
                ) THEN
                    CREATE TEXT SEARCH CONFIGURATION russian_nostop (COPY = pg_catalog.simple);
                    ALTER TEXT SEARCH CONFIGURATION russian_nostop
                        ALTER MAPPING FOR asciiword, asciihword, hword_asciipart,
                            word, hword, hword_part
                        WITH russian_stem_nostop;
                END IF;
            END $$;
            DROP INDEX IF EXISTS catalog_book_title_fts_idx;
            DROP INDEX IF EXISTS catalog_author_name_fts_idx;
            CREATE INDEX IF NOT EXISTS catalog_book_title_fts_idx
                ON catalog_book USING GIN (to_tsvector('russian_nostop', title));
            CREATE INDEX IF NOT EXISTS catalog_author_name_fts_idx
                ON catalog_author USING GIN (to_tsvector('russian_nostop', name));
            """,
            reverse_sql="""
            DROP INDEX IF EXISTS catalog_book_title_fts_idx;
            DROP INDEX IF EXISTS catalog_author_name_fts_idx;
            CREATE INDEX IF NOT EXISTS catalog_book_title_fts_idx
                ON catalog_book USING GIN (to_tsvector('russian', title));
            CREATE INDEX IF NOT EXISTS catalog_author_name_fts_idx
                ON catalog_author USING GIN (to_tsvector('russian', name));
            DROP TEXT SEARCH CONFIGURATION IF EXISTS russian_nostop;
            DROP TEXT SEARCH DICTIONARY IF EXISTS russian_stem_nostop;
            """,
        ),
    ]
