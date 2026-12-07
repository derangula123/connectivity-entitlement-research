import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv

# Load configuration from backend/.env
BACKEND_DIR = Path(__file__).resolve().parent
load_dotenv(BACKEND_DIR / ".env")


def get_connection(*, timeout_seconds: int | None = None):
    """Create a PostgreSQL connection using the configured database URL."""
    database_url = os.getenv("DATABASE_URL")

    if not database_url:
        raise RuntimeError(
            "DATABASE_URL is missing. Check the backend/.env file."
        )

    if timeout_seconds is None:
        return psycopg.connect(database_url)
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive.")
    return psycopg.connect(
        database_url,
        connect_timeout=timeout_seconds,
        options=f"-c statement_timeout={timeout_seconds * 1000}",
    )


def check_database_connection() -> bool:
    """Run a simple query to verify that PostgreSQL is reachable."""
    with get_connection() as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1;")
            result = cursor.fetchone()

    return result == (1,)