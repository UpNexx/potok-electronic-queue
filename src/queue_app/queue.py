"""Бизнес-логика электронной очереди: талоны, вызов, обслуживание, статистика."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from .db import now_iso, today_iso

# Допустимые переходы статусов талона
ACTIVE_STATUSES = ("waiting", "called", "in_service")


class QueueError(Exception):
    """Ошибка бизнес-правила (HTTP 409/422)."""

    def __init__(self, message: str, code: str = "queue_error", http_status: int = 409):
        super().__init__(message)
        self.code = code
        self.http_status = http_status


def _ticket_row_to_dict(row: sqlite3.Row) -> dict:
    return {k: row[k] for k in row.keys()}


def get_ticket(conn: sqlite3.Connection, ticket_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT t.*, s.name AS service_name, s.prefix AS service_prefix, "
        "w.title AS window_title, w.number AS window_number "
        "FROM tickets t JOIN services s ON s.id = t.service_id "
        "LEFT JOIN windows w ON w.id = t.window_id WHERE t.id = ?",
        (ticket_id,),
    ).fetchone()


def _public_ticket(row: sqlite3.Row) -> dict:
    d = _ticket_row_to_dict(row)
    d["priority"] = bool(d["priority"])
    return d


def next_number(conn: sqlite3.Connection, service_id: int, ticket_date: str) -> tuple[str, int]:
    """Следующий номер талона для услуги на дату: <prefix>-<seq:03d>."""
    service = conn.execute("SELECT prefix FROM services WHERE id = ?", (service_id,)).fetchone()
    if service is None:
        raise QueueError("Услуга не найдена", "service_not_found", 404)
    row = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM tickets WHERE service_id = ? AND ticket_date = ?",
        (service_id, ticket_date),
    ).fetchone()
    seq = row["max_seq"] + 1
    return f"{service['prefix']}-{seq:03d}", seq


def create_ticket(conn: sqlite3.Connection, service_id: int, priority: bool = False) -> dict:
    service = conn.execute("SELECT * FROM services WHERE id = ?", (service_id,)).fetchone()
    if service is None:
        raise QueueError("Услуга не найдена", "service_not_found", 404)
    if not service["active"]:
        raise QueueError("Эта услуга временно не оказывается", "service_inactive", 422)
    date = today_iso()
    conn.execute("BEGIN IMMEDIATE")
    try:
        number, seq = next_number(conn, service_id, date)
        cur = conn.execute(
            "INSERT INTO tickets (service_id, number, ticket_date, seq, priority, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, 'waiting', ?)",
            (service_id, number, date, seq, 1 if priority else 0, now_iso()),
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return _public_ticket(get_ticket(conn, cur.lastrowid))


def queue_rows(conn: sqlite3.Connection, ticket_date: str | None = None, service_id: int | None = None) -> list[dict]:
    date = ticket_date or today_iso()
    sql = (
        "SELECT t.*, s.name AS service_name, s.prefix AS service_prefix, "
        "w.title AS window_title, w.number AS window_number "
        "FROM tickets t JOIN services s ON s.id = t.service_id "
        "LEFT JOIN windows w ON w.id = t.window_id "
        "WHERE t.ticket_date = ?"
    )
    params: list = [date]
    if service_id:
        sql += " AND t.service_id = ?"
        params.append(service_id)
    sql += (
        " ORDER BY CASE t.status WHEN 'in_service' THEN 0 WHEN 'called' THEN 1 "
        "WHEN 'waiting' THEN 2 ELSE 3 END, t.priority DESC, t.seq"
    )
    return [_public_ticket(r) for r in conn.execute(sql, params)]


def position_in_queue(conn: sqlite3.Connection, ticket: sqlite3.Row) -> int | None:
    """Номер места ожидающего талона среди ожидающих (1 — следующий)."""
    if ticket["status"] != "waiting":
        return None
    row = conn.execute(
        "SELECT COUNT(*) AS ahead FROM tickets WHERE ticket_date = ? AND status = 'waiting' AND id != ? "
        "AND (priority > ? OR (priority = ? AND (created_at < ? OR (created_at = ? AND id < ?))))",
        (
            ticket["ticket_date"], ticket["id"], ticket["priority"], ticket["priority"],
            ticket["created_at"], ticket["created_at"], ticket["id"],
        ),
    ).fetchone()
    return row["ahead"] + 1


def public_ticket_with_position(conn: sqlite3.Connection, ticket_id: int) -> dict:
    row = get_ticket(conn, ticket_id)
    if row is None:
        raise QueueError("Талон не найден", "ticket_not_found", 404)
    d = _public_ticket(row)
    d["position"] = position_in_queue(conn, row)
    return d


def window_services(conn: sqlite3.Connection, window_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT s.* FROM window_services ws JOIN services s ON s.id = ws.service_id "
        "WHERE ws.window_id = ? AND s.active = 1 ORDER BY s.sort_order, s.id",
        (window_id,),
    ).fetchall()


def called_ticket_for_window(conn: sqlite3.Connection, window_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT t.*, s.name AS service_name, s.prefix AS service_prefix, w.title AS window_title, "
        "w.number AS window_number FROM tickets t JOIN services s ON s.id = t.service_id "
        "JOIN windows w ON w.id = t.window_id "
        "WHERE t.window_id = ? AND t.status IN ('called', 'in_service') AND t.ticket_date = ? "
        "ORDER BY CASE t.status WHEN 'in_service' THEN 0 ELSE 1 END, t.called_at DESC LIMIT 1",
        (window_id, today_iso()),
    ).fetchone()


def call_next(conn: sqlite3.Connection, window_id: int, operator_id: int,
              only_service_id: int | None = None) -> dict:
    """Вызвать следующего ожидающего в окно оператора."""
    window = conn.execute("SELECT * FROM windows WHERE id = ?", (window_id,)).fetchone()
    if window is None or not window["active"]:
        raise QueueError("Окно не найдено или неактивно", "window_not_found", 404)
    allowed = {r["id"] for r in window_services(conn, window_id)}
    if not allowed:
        raise QueueError("К окну не подключено ни одной услуги", "no_services", 422)
    if only_service_id is not None:
        if only_service_id not in allowed:
            raise QueueError("Услуга не обслуживается в этом окне", "service_not_allowed", 422)
        allowed = {only_service_id}

    date = today_iso()
    conn.execute("BEGIN IMMEDIATE")
    try:
        busy = conn.execute(
            "SELECT id FROM tickets WHERE window_id = ? AND ticket_date = ? "
            "AND status IN ('called', 'in_service') LIMIT 1",
            (window_id, date),
        ).fetchone()
        if busy is not None:
            raise QueueError("Сначала завершите обслуживание текущего посетителя", "window_busy", 409)

        placeholders = ",".join("?" * len(allowed))
        row = conn.execute(
            f"SELECT id FROM tickets WHERE ticket_date = ? AND status = 'waiting' "
            f"AND service_id IN ({placeholders}) "
            "ORDER BY priority DESC, created_at ASC, id ASC LIMIT 1",
            [date, *sorted(allowed)],
        ).fetchone()
        if row is None:
            conn.execute("COMMIT")
            raise QueueError("В очереди нет ожидающих", "empty_queue", 404)
        conn.execute(
            "UPDATE tickets SET status = 'called', called_at = ?, window_id = ?, operator_id = ? "
            "WHERE id = ? AND status = 'waiting'",
            (now_iso(), window_id, operator_id, row["id"]),
        )
        conn.execute("COMMIT")
    except QueueError:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return public_ticket_with_position(conn, row["id"])


def start_service(conn: sqlite3.Connection, ticket_id: int, operator_id: int) -> dict:
    row = get_ticket(conn, ticket_id)
    if row is None:
        raise QueueError("Талон не найден", "ticket_not_found", 404)
    if row["status"] != "called":
        raise QueueError("Начать обслуживание можно только для вызванного талона", "invalid_transition", 409)
    if row["operator_id"] != operator_id:
        raise QueueError("Талон вызван другим оператором", "not_your_ticket", 403)
    conn.execute(
        "UPDATE tickets SET status = 'in_service', started_at = ? WHERE id = ?",
        (now_iso(), ticket_id),
    )
    return public_ticket_with_position(conn, ticket_id)


def complete_service(conn: sqlite3.Connection, ticket_id: int, operator_id: int,
                     note: str = "") -> dict:
    row = get_ticket(conn, ticket_id)
    if row is None:
        raise QueueError("Талон не найден", "ticket_not_found", 404)
    if row["status"] not in ("called", "in_service"):
        raise QueueError("Завершить можно только активный талон", "invalid_transition", 409)
    if row["operator_id"] != operator_id:
        raise QueueError("Талон вызван другим оператором", "not_your_ticket", 403)
    conn.execute(
        "UPDATE tickets SET status = 'served', finished_at = ?, note = ? WHERE id = ?",
        (now_iso(), note[:500], ticket_id),
    )
    return public_ticket_with_position(conn, ticket_id)


def skip_ticket(conn: sqlite3.Connection, ticket_id: int, operator_id: int) -> dict:
    row = get_ticket(conn, ticket_id)
    if row is None:
        raise QueueError("Талон не найден", "ticket_not_found", 404)
    if row["status"] not in ("called", "in_service"):
        raise QueueError("Неявку можно отметить только для вызванного талона", "invalid_transition", 409)
    if row["operator_id"] != operator_id:
        raise QueueError("Талон вызван другим оператором", "not_your_ticket", 403)
    conn.execute(
        "UPDATE tickets SET status = 'skipped', finished_at = ? WHERE id = ?",
        (now_iso(), ticket_id),
    )
    return public_ticket_with_position(conn, ticket_id)


def cancel_ticket(conn: sqlite3.Connection, ticket_id: int) -> dict:
    row = get_ticket(conn, ticket_id)
    if row is None:
        raise QueueError("Талон не найден", "ticket_not_found", 404)
    if row["status"] != "waiting":
        raise QueueError("Отменить можно только ожидающий талон", "invalid_transition", 409)
    conn.execute(
        "UPDATE tickets SET status = 'cancelled', finished_at = ? WHERE id = ?",
        (now_iso(), ticket_id),
    )
    return public_ticket_with_position(conn, ticket_id)


def stats(conn: sqlite3.Connection, date: str | None = None) -> dict:
    date = date or today_iso()
    totals = {r["status"]: r["n"] for r in conn.execute(
        "SELECT status, COUNT(*) AS n FROM tickets WHERE ticket_date = ? GROUP BY status", (date,)
    )}
    by_service = []
    for svc in conn.execute("SELECT id, name, prefix FROM services ORDER BY sort_order, id"):
        counts = {r["status"]: r["n"] for r in conn.execute(
            "SELECT status, COUNT(*) AS n FROM tickets WHERE ticket_date = ? AND service_id = ? GROUP BY status",
            (date, svc["id"]),
        )}
        by_service.append({"service_id": svc["id"], "name": svc["name"], "prefix": svc["prefix"], "counts": counts})

    def _avg_minutes(start_col: str, end_col: str) -> float | None:
        rows = conn.execute(
            f"SELECT {start_col} AS a, {end_col} AS b FROM tickets WHERE ticket_date = ? "
            f"AND {start_col} IS NOT NULL AND {end_col} IS NOT NULL", (date,)
        ).fetchall()
        if not rows:
            return None
        total = sum((datetime.fromisoformat(r["b"]) - datetime.fromisoformat(r["a"])).total_seconds() for r in rows)
        return round(total / len(rows) / 60, 1)

    total = sum(totals.values())
    served = totals.get("served", 0)
    return {
        "date": date,
        "total": total,
        "waiting": totals.get("waiting", 0),
        "called": totals.get("called", 0),
        "in_service": totals.get("in_service", 0),
        "served": served,
        "skipped": totals.get("skipped", 0),
        "cancelled": totals.get("cancelled", 0),
        "avg_wait_minutes": _avg_minutes("created_at", "called_at"),
        "avg_service_minutes": _avg_minutes("started_at", "finished_at"),
        "served_share": round(served / total * 100) if total else 0,
        "by_service": by_service,
    }


def forecast_wait_minutes(conn: sqlite3.Connection, ticket: sqlite3.Row) -> int:
    """Оценка ожидания: позиция * средняя длительность услуги (по справочнику)."""
    pos = position_in_queue(conn, ticket) or 0
    svc = conn.execute("SELECT avg_minutes FROM services WHERE id = ?", (ticket["service_id"],)).fetchone()
    return int(pos * (svc["avg_minutes"] if svc else 10))
