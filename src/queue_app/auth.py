"""Аутентификация: хеширование паролей и сессии в SQLite."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
from datetime import datetime, timedelta

from . import config

_ITERATIONS = 120_000


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    """Вернуть строку вида pbkdf2_sha256$<salt>$<hash>."""
    if salt is None:
        salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _ITERATIONS)
    return f"pbkdf2_sha256${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, salt_hex, digest_hex = stored.split("$")
    except ValueError:
        return False
    if algorithm != "pbkdf2_sha256":
        return False
    candidate = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), _ITERATIONS
    )
    return hmac.compare_digest(candidate.hex(), digest_hex)


class AuthError(Exception):
    pass


def login(conn: sqlite3.Connection, username: str, password: str) -> tuple[str, dict]:
    row = conn.execute("SELECT * FROM users WHERE username = ?", (username.strip(),)).fetchone()
    if row is None or not row["active"] or not verify_password(password, row["password_hash"]):
        raise AuthError("Неверное имя пользователя или пароль")
    token = secrets.token_urlsafe(32)
    now = datetime.now().astimezone()
    expires = now + timedelta(hours=config.SESSION_TTL_HOURS)
    conn.execute(
        "INSERT INTO sessions (token, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
        (token, row["id"], now.isoformat(timespec="seconds"), expires.isoformat(timespec="seconds")),
    )
    return token, public_user(row)


def logout(conn: sqlite3.Connection, token: str) -> None:
    conn.execute("DELETE FROM sessions WHERE token = ?", (token,))


def public_user(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "username": row["username"],
        "full_name": row["full_name"],
        "role": row["role"],
        "window_id": row["window_id"],
        "active": bool(row["active"]),
    }


def user_by_token(conn: sqlite3.Connection, token: str | None) -> dict | None:
    if not token:
        return None
    row = conn.execute(
        "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token = ?",
        (token,),
    ).fetchone()
    if row is None:
        return None
    expires = conn.execute("SELECT expires_at FROM sessions WHERE token = ?", (token,)).fetchone()
    if expires is None or datetime.fromisoformat(expires["expires_at"]) < datetime.now().astimezone():
        logout(conn, token)
        return None
    if not row["active"]:
        return None
    return public_user(row)
