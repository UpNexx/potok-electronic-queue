"""Тесты бизнес-логики электронной очереди (unittest, без внешних зависимостей)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from queue_app import auth, db, queue  # noqa: E402


class QueueTestCase(unittest.TestCase):
    def setUp(self):
        # Временная БД в папке проекта: на Windows очистка системного TEMP бывает недоступна
        self.tmp_path = ROOT / "tests" / "_tmp"
        self.tmp_path.mkdir(exist_ok=True)
        self.db_path = self.tmp_path / f"test_{id(self)}.sqlite3"
        db.init_db(self.db_path, seed=True, reset=True)
        self.conn = db.connect(self.db_path)
        self.services = [r["id"] for r in self.conn.execute("SELECT id FROM services ORDER BY id")]
        self.windows = [r["id"] for r in self.conn.execute("SELECT id FROM windows ORDER BY id")]

    def tearDown(self):
        self.conn.close()
        for suffix in ("", "-wal", "-shm"):
            f = Path(str(self.db_path) + suffix)
            if f.exists():
                f.unlink(missing_ok=True)

    def test_init_creates_reference_data(self):
        self.assertEqual(self.conn.execute("SELECT COUNT(*) n FROM services").fetchone()["n"], 4)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) n FROM windows").fetchone()["n"], 3)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) n FROM users").fetchone()["n"], 3)

    def test_ticket_numbers_increment_per_service(self):
        a1 = queue.create_ticket(self.conn, self.services[0])
        a2 = queue.create_ticket(self.conn, self.services[0])
        b1 = queue.create_ticket(self.conn, self.services[1])
        self.assertEqual(a1["number"], "A-001")
        self.assertEqual(a2["number"], "A-002")
        self.assertEqual(b1["number"], "B-001")
        self.assertEqual(a1["status"], "waiting")

    def test_position_and_priority(self):
        t1 = queue.create_ticket(self.conn, self.services[0])
        t2 = queue.create_ticket(self.conn, self.services[0], priority=True)
        t3 = queue.create_ticket(self.conn, self.services[0])
        self.assertEqual(queue.public_ticket_with_position(self.conn, t1["id"])["position"], 2)
        self.assertEqual(queue.public_ticket_with_position(self.conn, t2["id"])["position"], 1)
        self.assertEqual(queue.public_ticket_with_position(self.conn, t3["id"])["position"], 3)

    def test_priority_ticket_called_first(self):
        queue.create_ticket(self.conn, self.services[0])
        p = queue.create_ticket(self.conn, self.services[0], priority=True)
        called = queue.call_next(self.conn, self.windows[2], operator_id=2)
        self.assertEqual(called["id"], p["id"])
        self.assertEqual(called["status"], "called")

    def test_lifecycle_call_start_complete(self):
        t = queue.create_ticket(self.conn, self.services[0])
        called = queue.call_next(self.conn, self.windows[0], operator_id=2)
        self.assertEqual(called["status"], "called")
        started = queue.start_service(self.conn, t["id"], operator_id=2)
        self.assertEqual(started["status"], "in_service")
        done = queue.complete_service(self.conn, t["id"], operator_id=2, note="ok")
        self.assertEqual(done["status"], "served")
        self.assertIsNotNone(done["finished_at"])

    def test_window_busy_blocks_second_call(self):
        queue.create_ticket(self.conn, self.services[0])
        queue.create_ticket(self.conn, self.services[0])
        queue.call_next(self.conn, self.windows[0], operator_id=2)
        with self.assertRaises(queue.QueueError) as ctx:
            queue.call_next(self.conn, self.windows[0], operator_id=2)
        self.assertEqual(ctx.exception.code, "window_busy")

    def test_empty_queue_error(self):
        with self.assertRaises(queue.QueueError) as ctx:
            queue.call_next(self.conn, self.windows[0], operator_id=2)
        self.assertEqual(ctx.exception.code, "empty_queue")

    def test_call_only_allowed_services(self):
        # У окна №1 (индекс 0) услуги 01 и 03; талон по услуге 02 ему недоступен
        b = queue.create_ticket(self.conn, self.services[1])
        with self.assertRaises(queue.QueueError) as ctx:
            queue.call_next(self.conn, self.windows[0], operator_id=2)
        self.assertEqual(ctx.exception.code, "empty_queue")
        called = queue.call_next(self.conn, self.windows[1], operator_id=3)
        self.assertEqual(called["id"], b["id"])

    def test_only_another_operator_cannot_complete(self):
        t = queue.create_ticket(self.conn, self.services[0])
        queue.call_next(self.conn, self.windows[0], operator_id=2)
        with self.assertRaises(queue.QueueError) as ctx:
            queue.start_service(self.conn, t["id"], operator_id=3)
        self.assertEqual(ctx.exception.code, "not_your_ticket")

    def test_skip_ticket(self):
        t = queue.create_ticket(self.conn, self.services[0])
        queue.call_next(self.conn, self.windows[0], operator_id=2)
        skipped = queue.skip_ticket(self.conn, t["id"], operator_id=2)
        self.assertEqual(skipped["status"], "skipped")
        # окно снова свободно
        queue.create_ticket(self.conn, self.services[0])
        called = queue.call_next(self.conn, self.windows[0], operator_id=2)
        self.assertEqual(called["status"], "called")

    def test_cancel_waiting_ticket(self):
        t = queue.create_ticket(self.conn, self.services[0])
        cancelled = queue.cancel_ticket(self.conn, t["id"])
        self.assertEqual(cancelled["status"], "cancelled")
        with self.assertRaises(queue.QueueError):
            queue.cancel_ticket(self.conn, t["id"])

    def test_cancel_non_waiting_forbidden(self):
        t = queue.create_ticket(self.conn, self.services[0])
        queue.call_next(self.conn, self.windows[0], operator_id=2)
        with self.assertRaises(queue.QueueError) as ctx:
            queue.cancel_ticket(self.conn, t["id"])
        self.assertEqual(ctx.exception.code, "invalid_transition")

    def test_inactive_service_cannot_issue_ticket(self):
        self.conn.execute("UPDATE services SET active = 0 WHERE id = ?", (self.services[0],))
        with self.assertRaises(queue.QueueError) as ctx:
            queue.create_ticket(self.conn, self.services[0])
        self.assertEqual(ctx.exception.code, "service_inactive")

    def test_stats_counts_and_shares(self):
        a = queue.create_ticket(self.conn, self.services[0])
        b = queue.create_ticket(self.conn, self.services[0])
        queue.create_ticket(self.conn, self.services[0])
        queue.cancel_ticket(self.conn, b["id"])
        queue.call_next(self.conn, self.windows[0], operator_id=2)
        queue.start_service(self.conn, a["id"], operator_id=2)
        queue.complete_service(self.conn, a["id"], operator_id=2)
        s = queue.stats(self.conn)
        self.assertEqual(s["total"], 3)
        self.assertEqual(s["served"], 1)
        self.assertEqual(s["waiting"], 1)
        self.assertEqual(s["cancelled"], 1)
        self.assertEqual(s["served_share"], 33)

    def test_forecast_wait(self):
        queue.create_ticket(self.conn, self.services[0])  # avg 8 минут
        second = queue.create_ticket(self.conn, self.services[0])
        t = queue.get_ticket(self.conn, second["id"])
        self.assertEqual(queue.forecast_wait_minutes(self.conn, t), 16)

    def test_password_hash_and_verify(self):
        stored = auth.hash_password("secret123")
        self.assertNotIn("secret123", stored)
        self.assertTrue(auth.verify_password("secret123", stored))
        self.assertFalse(auth.verify_password("wrong", stored))

    def test_login_sessions_and_logout(self):
        token, user = auth.login(self.conn, "admin", "admin123")
        self.assertEqual(user["role"], "admin")
        self.assertIsNotNone(auth.user_by_token(self.conn, token))
        auth.logout(self.conn, token)
        self.assertIsNone(auth.user_by_token(self.conn, token))
        with self.assertRaises(auth.AuthError):
            auth.login(self.conn, "admin", "wrong")

    def test_session_expiry_rejected(self):
        token, _ = auth.login(self.conn, "operator1", "operator123")
        self.conn.execute("UPDATE sessions SET expires_at = '2000-01-01T00:00:00+00:00'")
        self.assertIsNone(auth.user_by_token(self.conn, token))


if __name__ == "__main__":
    unittest.main(verbosity=2)
