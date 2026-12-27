"""Настройки приложения, переопределяемые переменными окружения."""
from __future__ import annotations

import os
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
WEB_DIR = ROOT_DIR / "web"
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"

DEFAULT_DB_PATH = ROOT_DIR / "data" / "queue.sqlite3"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000

SESSION_TTL_HOURS = 12


def db_path() -> Path:
    return Path(os.environ.get("QUEUE_DB", str(DEFAULT_DB_PATH)))


def host() -> str:
    return os.environ.get("QUEUE_HOST", DEFAULT_HOST)


def port() -> int:
    return int(os.environ.get("QUEUE_PORT", str(DEFAULT_PORT)))
