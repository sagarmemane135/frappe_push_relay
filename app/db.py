"""SQLite persistence layer for registered Frappe sites, FCM tokens, and topics."""

import hashlib
import hmac
import secrets
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


def _hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


class RelayDB:
    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sites (
                    site_name TEXT PRIMARY KEY,
                    api_key TEXT NOT NULL UNIQUE,
                    api_secret_hash TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
                );

                CREATE TABLE IF NOT EXISTS device_tokens (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    site_name TEXT NOT NULL,
                    project_name TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    fcm_token TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    UNIQUE(site_name, project_name, user_id, fcm_token)
                );

                CREATE INDEX IF NOT EXISTS idx_tokens_lookup
                    ON device_tokens(site_name, project_name, user_id);

                CREATE TABLE IF NOT EXISTS topics (
                    site_name TEXT NOT NULL,
                    project_name TEXT NOT NULL,
                    topic_name TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    PRIMARY KEY (site_name, project_name, topic_name)
                );

                CREATE TABLE IF NOT EXISTS topic_subscriptions (
                    site_name TEXT NOT NULL,
                    project_name TEXT NOT NULL,
                    topic_name TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    PRIMARY KEY (site_name, project_name, topic_name, user_id)
                );
                """
            )

    # --- Site credentials ---

    def issue_site_credentials(self, site_name: str) -> tuple[str, str]:
        api_key = secrets.token_hex(16)     # 32 chars
        api_secret = secrets.token_hex(24)  # 48 chars
        secret_hash = _hash_secret(api_secret)

        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO sites (site_name, api_key, api_secret_hash, enabled, updated_at)
                VALUES (?, ?, ?, 1, datetime('now'))
                ON CONFLICT(site_name) DO UPDATE SET
                    api_key = excluded.api_key,
                    api_secret_hash = excluded.api_secret_hash,
                    enabled = 1,
                    updated_at = datetime('now')
                """,
                (site_name, api_key, secret_hash),
            )
        return api_key, api_secret

    def verify_site_credentials(self, site_name: str, api_key: str, api_secret: str) -> bool:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT api_key, api_secret_hash, enabled FROM sites WHERE site_name = ?",
                (site_name,),
            ).fetchone()
        if not row or not row["enabled"]:
            return False
        if not hmac.compare_digest(row["api_key"], api_key):
            return False
        return hmac.compare_digest(row["api_secret_hash"], _hash_secret(api_secret))

    # --- Device tokens ---

    def add_token(self, site_name: str, project_name: str, user_id: str, fcm_token: str) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO device_tokens (site_name, project_name, user_id, fcm_token)
                VALUES (?, ?, ?, ?)
                """,
                (site_name, project_name, user_id, fcm_token),
            )

    def remove_token(self, site_name: str, project_name: str, user_id: str, fcm_token: str) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                DELETE FROM device_tokens
                WHERE site_name = ? AND project_name = ? AND user_id = ? AND fcm_token = ?
                """,
                (site_name, project_name, user_id, fcm_token),
            )

    def delete_dead_tokens(self, site_name: str, project_name: str, dead_tokens: list[str]) -> None:
        if not dead_tokens:
            return
        placeholders = ",".join("?" for _ in dead_tokens)
        with self._conn() as conn:
            conn.execute(
                f"""
                DELETE FROM device_tokens
                WHERE site_name = ? AND project_name = ? AND fcm_token IN ({placeholders})
                """,
                [site_name, project_name, *dead_tokens],
            )

    def get_user_tokens(self, site_name: str, project_name: str, user_id: str) -> list[str]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT fcm_token FROM device_tokens
                WHERE site_name = ? AND project_name = ? AND user_id = ?
                """,
                (site_name, project_name, user_id),
            ).fetchall()
        return [r["fcm_token"] for r in rows]

    # --- Topics ---

    def add_topic(self, site_name: str, project_name: str, topic_name: str) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO topics (site_name, project_name, topic_name)
                VALUES (?, ?, ?)
                """,
                (site_name, project_name, topic_name),
            )

    def remove_topic(self, site_name: str, project_name: str, topic_name: str) -> None:
        with self._conn() as conn:
            conn.execute(
                "DELETE FROM topic_subscriptions WHERE site_name = ? AND project_name = ? AND topic_name = ?",
                (site_name, project_name, topic_name),
            )
            conn.execute(
                "DELETE FROM topics WHERE site_name = ? AND project_name = ? AND topic_name = ?",
                (site_name, project_name, topic_name),
            )

    def subscribe_topic(self, site_name: str, project_name: str, topic_name: str, user_id: str) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO topics (site_name, project_name, topic_name)
                VALUES (?, ?, ?)
                """,
                (site_name, project_name, topic_name),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO topic_subscriptions (site_name, project_name, topic_name, user_id)
                VALUES (?, ?, ?, ?)
                """,
                (site_name, project_name, topic_name, user_id),
            )

    def unsubscribe_topic(self, site_name: str, project_name: str, topic_name: str, user_id: str) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                DELETE FROM topic_subscriptions
                WHERE site_name = ? AND project_name = ? AND topic_name = ? AND user_id = ?
                """,
                (site_name, project_name, topic_name, user_id),
            )

    def get_topic_tokens(self, site_name: str, project_name: str, topic_name: str) -> list[str]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT dt.fcm_token
                FROM device_tokens dt
                INNER JOIN topic_subscriptions ts
                    ON dt.site_name = ts.site_name
                   AND dt.project_name = ts.project_name
                   AND dt.user_id = ts.user_id
                WHERE ts.site_name = ? AND ts.project_name = ? AND ts.topic_name = ?
                """,
                (site_name, project_name, topic_name),
            ).fetchall()
        return [r["fcm_token"] for r in rows]
