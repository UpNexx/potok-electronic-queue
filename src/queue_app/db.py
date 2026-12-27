"""Работа с базой данных SQLite и начальное наполнение справочников."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from . import config
from .auth import hash_password

DEMO_ADMIN_PASSWORD = "admin123"
DEMO_OPERATOR_PASSWORD = "operator123"

DEFAULT_SERVICES = [
    ("01", "A", "Приём обращений граждан", "Первичное обращение, регистрация и направление специалисту", 8, 1),
    ("02", "B", "Выдача справок и документов", "Справки, выписки и дубликаты документов", 6, 2),
    ("03", "C", "Запись на личный приём", "Запись к руководителю и специалистам по графику", 5, 3),
    ("04", "D", "Консультация по услугам", "Разъяснение порядка получения услуги", 10, 4),
]

DEFAULT_WINDOWS = [
    ("1", "Окно № 1 — приём обращений", ["A", "C"]),
    ("2", "Окно № 2 — справки и документы", ["B", "D"]),
    ("3", "Окно № 3 — универсальное", ["A", "B", "C", "D"]),
]


def connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    """Открыть соединение с базой. Каждый вызов создаёт новый объект."""
    path = Path(db_path) if db_path else config.db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def today_iso() -> str:
    return datetime.now().astimezone().date().isoformat()


def schema_version(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT value FROM schema_meta WHERE key = 'version'").fetchone()
    return row["value"] if row else None


def apply_schema(conn: sqlite3.Connection) -> None:
    sql = config.SCHEMA_PATH.read_text(encoding="utf-8")
    conn.executescript(sql)
    conn.execute(
        "INSERT INTO schema_meta (key, value) VALUES ('version', '1') "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
    )


def seed_reference(conn: sqlite3.Connection) -> None:
    """Заполнить справочники и демонстрационные учётные записи, если они пусты."""
    if conn.execute("SELECT COUNT(*) AS n FROM services").fetchone()["n"] == 0:
        conn.executemany(
            "INSERT INTO services (code, prefix, name, description, avg_minutes, sort_order) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            DEFAULT_SERVICES,
        )

    prefix_to_id = {r["prefix"]: r["id"] for r in conn.execute("SELECT id, prefix FROM services")}

    if conn.execute("SELECT COUNT(*) AS n FROM windows").fetchone()["n"] == 0:
        for number, title, prefixes in DEFAULT_WINDOWS:
            cur = conn.execute("INSERT INTO windows (number, title) VALUES (?, ?)", (number, title))
            window_id = cur.lastrowid
            for p in prefixes:
                if p in prefix_to_id:
                    conn.execute(
                        "INSERT OR IGNORE INTO window_services (window_id, service_id) VALUES (?, ?)",
                        (window_id, prefix_to_id[p]),
                    )

    if conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"] == 0:
        window_ids = [r["id"] for r in conn.execute("SELECT id FROM windows ORDER BY id")]
        created = now_iso()
        conn.execute(
            "INSERT INTO users (username, full_name, password_hash, role, window_id, created_at) "
            "VALUES (?, ?, ?, 'admin', NULL, ?)",
            ("admin", "Администратор системы", hash_password(DEMO_ADMIN_PASSWORD), created),
        )
        for i, username in enumerate(("operator1", "operator2"), start=1):
            if i - 1 < len(window_ids):
                conn.execute(
                    "INSERT INTO users (username, full_name, password_hash, role, window_id, created_at) "
                    "VALUES (?, ?, ?, 'operator', ?, ?)",
                    (
                        username,
                        f"Оператор окна № {i}",
                        hash_password(DEMO_OPERATOR_PASSWORD),
                        window_ids[i - 1],
                        created,
                    ),
                )


def init_db(db_path: str | Path | None = None, *, seed: bool = True, reset: bool = False) -> Path:
    """Создать базу и применить схему. reset=True удаляет существующий файл БД."""
    path = Path(db_path) if db_path else config.db_path()
    if reset and path.exists():
        path.unlink()
        for suffix in ("-wal", "-shm"):
            side = Path(str(path) + suffix)
            if side.exists():
                side.unlink()
    conn = connect(path)
    try:
        apply_schema(conn)
        if seed:
            seed_reference(conn)
    finally:
        conn.close()
    return path


def prune_expired_sessions(conn: sqlite3.Connection) -> int:
    """Удалить просроченные сессии; возвращает количество удалённых записей."""
    cur = conn.execute(
        "DELETE FROM sessions WHERE expires_at < ?",
        (datetime.now().astimezone().isoformat(timespec="seconds"),),
    )
    return cur.rowcount


def new_session_ttl() -> timedelta:
    return timedelta(hours=config.SESSION_TTL_HOURS)
