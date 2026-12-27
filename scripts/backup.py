"""Корректная резервная копия базы SQLite через Connection.backup().

Запуск:
    python scripts/backup.py [путь_к_бд] [каталог_копий]

По умолчанию копирует data/queue.sqlite3 в backups/queue_YYYYMMDD-HHMMSS.sqlite3.
Копия снимается согласованно даже при работающем сервере.
"""
from __future__ import annotations

import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from queue_app import config  # noqa: E402


def main(argv: list[str]) -> int:
    src = Path(argv[1]) if len(argv) > 1 else config.db_path()
    dest_dir = Path(argv[2]) if len(argv) > 2 else ROOT / "backups"
    if not src.exists():
        print(f"База не найдена: {src}")
        return 1
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = dest_dir / f"queue_{stamp}.sqlite3"
    source = sqlite3.connect(str(src))
    try:
        target = sqlite3.connect(str(dest))
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()
    print(f"Резервная копия: {dest} ({dest.stat().st_size} байт)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
