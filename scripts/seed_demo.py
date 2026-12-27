"""Заполнить демонстрационную базу реалистичным сценарием рабочего дня.

Запуск из корня проекта:
    python scripts/seed_demo.py                 # база по умолчанию (data/queue.sqlite3)
    python scripts/seed_demo.py path/to/db.sqlite3

Сценарий: 4 обслуженных талона, 4 ожидающих, 1 вызванный (окно № 2) и
1 обслуживаемый (окно № 1). Время создания/вызова/завершения талонов
расставляется на текущую дату, чтобы статистика и прогноз ожидания были
содержательными.
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from queue_app import config, db, queue  # noqa: E402


def at(hh: int, mm: int) -> str:
    d = datetime.now().astimezone().replace(hour=hh, minute=mm, second=0, microsecond=0)
    return d.isoformat(timespec="seconds")


def main(db_arg: str | None = None) -> int:
    path = Path(db_arg) if db_arg else config.db_path()
    db.init_db(path, reset=True)
    conn = db.connect(path)
    try:
        svc = {r["prefix"]: r["id"] for r in conn.execute("SELECT id, prefix FROM services")}
        win = [r["id"] for r in conn.execute("SELECT id FROM windows ORDER BY id")]
        users = {r["username"]: r["id"] for r in conn.execute("SELECT id, username FROM users")}

        op1, op2 = users["operator1"], users["operator2"]

        def times(ticket: dict, **kw):
            cols = {k: v for k, v in kw.items() if v is not None}
            sets = ", ".join(f"{c} = ?" for c in cols)
            conn.execute(f"UPDATE tickets SET {sets} WHERE id = ?", [*cols.values(), ticket["id"]])

        def served(prefix: str, window_id: int, operator_id: int, t: dict, note: str = ""):
            t0 = queue.create_ticket(conn, svc[prefix])
            called = queue.call_next(conn, window_id, operator_id)
            assert called["id"] == t0["id"]
            queue.start_service(conn, t0["id"], operator_id)
            queue.complete_service(conn, t0["id"], operator_id, note)
            times(t0, created_at=t["created"], called_at=t["called"], started_at=t["started"], finished_at=t["finished"])

        served("A", win[0], op1, {"created": at(9, 2), "called": at(9, 8), "started": at(9, 9), "finished": at(9, 16)},
               "Принято обращение, назначен специалист")
        served("B", win[1], op2, {"created": at(9, 3), "called": at(9, 8), "started": at(9, 9), "finished": at(9, 15)},
               "Выдана справка")
        served("C", win[0], op1, {"created": at(9, 5), "called": at(9, 16), "started": at(9, 16), "finished": at(9, 23)},
               "Запись на личный приём подтверждена")
        served("D", win[1], op2, {"created": at(9, 17), "called": at(9, 24), "started": at(9, 25), "finished": at(9, 38)},
               "Проведена консультация")

        # Ожидающие в очереди
        waiting_spec = [
            ("A", True, at(9, 28)),   # приоритетный талон
            ("B", False, at(9, 30)),
            ("A", False, at(9, 32)),
            ("C", False, at(9, 35)),
            ("B", False, at(9, 37)),
            ("D", False, at(9, 41)),
        ]
        created = []
        for prefix, priority, when in waiting_spec:
            t = queue.create_ticket(conn, svc[prefix], priority)
            times(t, created_at=when)
            created.append(t)

        # Окно №1 обслуживает приоритетный A-002, окно №2 вызвало B-002
        a_called = queue.call_next(conn, win[0], op1)
        queue.start_service(conn, a_called["id"], op1)
        times(a_called, called_at=at(9, 47), started_at=at(9, 48))

        b_called = queue.call_next(conn, win[1], op2)
        times(b_called, called_at=at(9, 47))

        print("Демо-данные созданы:", path)
        print("Талонов:", conn.execute("SELECT COUNT(*) AS n FROM tickets").fetchone()["n"])
        for r in conn.execute(
            "SELECT t.number, t.status, s.name FROM tickets t JOIN services s ON s.id = t.service_id "
            "WHERE t.ticket_date = ? ORDER BY t.id", (db.today_iso(),)
        ):
            print(f"  {r['number']:<7} {r['status']:<11} {r['name']}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1] if len(sys.argv) > 1 else None))
