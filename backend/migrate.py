from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from db import get_connection


MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def ensure_migration_table(connection: psycopg.Connection) -> None:
    """Create the migration history table if it does not exist."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                migration_name TEXT PRIMARY KEY,
                applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )


def apply_migrations() -> None:
    """Apply each SQL migration once, in filename order."""
    if not MIGRATIONS_DIR.is_dir():
        raise FileNotFoundError(
            f"Migration directory not found: {MIGRATIONS_DIR}"
        )

    migration_files = sorted(MIGRATIONS_DIR.glob("*.sql"))

    if not migration_files:
        raise FileNotFoundError(
            f"No SQL migration files found in {MIGRATIONS_DIR}"
        )

    with get_connection() as connection:
        connection.row_factory = dict_row
        ensure_migration_table(connection)

        for migration_file in migration_files:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT migration_name FROM schema_migrations "
                    "WHERE migration_name = %s",
                    (migration_file.name,),
                )
                already_applied = cursor.fetchone()

            if already_applied:
                print(f"SKIP: {migration_file.name} (already applied)")
                continue

            sql = migration_file.read_text(encoding="utf-8")

            try:
                # Psycopg manages the transaction.
                # The SQL migration file must not contain its own
                # BEGIN or COMMIT statements.
                with connection.transaction():
                    with connection.cursor() as cursor:
                        cursor.execute(sql)
                        cursor.execute(
                            """
                            INSERT INTO schema_migrations (migration_name)
                            VALUES (%s)
                            """,
                            (migration_file.name,),
                        )

                print(f"APPLIED: {migration_file.name}")

            except Exception as exc:
                raise RuntimeError(
                    f"Migration failed: {migration_file.name}. "
                    "The migration transaction was rolled back. "
                    f"Database error: {exc}"
                ) from exc


    print("Database migrations completed successfully.")


if __name__ == "__main__":
    apply_migrations()
