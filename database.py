import os
import uuid
from typing import Any, Dict, Optional, Tuple

import psycopg2
from psycopg2.extras import Json
from dotenv import load_dotenv

load_dotenv()


def get_connection():
    """Return a psycopg2 connection using DATABASE_URL from st.secrets or os.environ."""
    url: Optional[str] = None

    try:
        import streamlit as st
        if hasattr(st, "secrets") and "DATABASE_URL" in st.secrets:
            url = st.secrets["DATABASE_URL"]
    except Exception:
        pass

    if not url:
        url = os.environ.get("DATABASE_URL")

    if not url or not str(url).strip():
        raise RuntimeError(
            "DATABASE_URL is not configured. Set it in Streamlit secrets (.streamlit/secrets.toml) "
            "or in your local .env / environment variables."
        )

    return psycopg2.connect(str(url).strip())


def init_db() -> None:
    """Create the invoice_sessions table if it does not already exist."""
    conn = get_connection()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS invoice_sessions (
                    doc_id UUID PRIMARY KEY,
                    original_pdf BYTEA NOT NULL,
                    edit_state JSONB NOT NULL DEFAULT '{}'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
        conn.commit()
    finally:
        conn.close()


def save_document(
    doc_id: str,
    pdf_bytes: bytes,
    edit_state: Optional[Dict[str, Any]] = None,
) -> None:
    """Upsert a document's original PDF bytes and edit state by doc_id."""
    normalized_id = str(uuid.UUID(str(doc_id)))
    payload = edit_state if edit_state is not None else {}

    conn = get_connection()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO invoice_sessions (doc_id, original_pdf, edit_state, created_at, updated_at)
                VALUES (%s, %s, %s, NOW(), NOW())
                ON CONFLICT (doc_id) DO UPDATE SET
                    original_pdf = EXCLUDED.original_pdf,
                    edit_state = EXCLUDED.edit_state,
                    updated_at = NOW();
                """,
                (normalized_id, psycopg2.Binary(pdf_bytes), Json(payload)),
            )
        conn.commit()
    finally:
        conn.close()


def load_document(doc_id: str) -> Optional[Tuple[bytes, Dict[str, Any]]]:
    """Load (pdf_bytes, edit_state) for doc_id, or return None if not found."""
    try:
        normalized_id = str(uuid.UUID(str(doc_id)))
    except (ValueError, TypeError):
        return None

    conn = get_connection()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT original_pdf, edit_state
                FROM invoice_sessions
                WHERE doc_id = %s;
                """,
                (normalized_id,),
            )
            row = cursor.fetchone()
    finally:
        conn.close()

    if not row:
        return None

    pdf_bytes = bytes(row[0])
    edit_state = row[1] if isinstance(row[1], dict) else {}
    return pdf_bytes, edit_state


def delete_document(doc_id: str) -> bool:
    """Delete a document session row by doc_id. Returns True if a row was deleted."""
    try:
        normalized_id = str(uuid.UUID(str(doc_id)))
    except (ValueError, TypeError):
        return False

    conn = get_connection()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "DELETE FROM invoice_sessions WHERE doc_id = %s;",
                (normalized_id,),
            )
            deleted = cursor.rowcount > 0
        conn.commit()
    finally:
        conn.close()

    return deleted


def cleanup_expired_documents(hours: int = 24) -> int:
    """Delete document session rows older than the given number of hours."""
    conn = get_connection()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "DELETE FROM invoice_sessions WHERE created_at < NOW() - (%s * INTERVAL '1 hour');",
                (hours,),
            )
            deleted_count = cursor.rowcount
        conn.commit()
    finally:
        conn.close()

    return deleted_count
