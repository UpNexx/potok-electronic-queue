"""HTTP-сервер электронной очереди «Поток» (стандартная библиотека Python)."""
from __future__ import annotations

import json
import mimetypes
import re
import sys
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import __version__, auth, config, db, queue

SESSION_COOKIE = "queue_session"
MAX_BODY = 1024 * 1024


def _json_default(value):
    if isinstance(value, bool):
        return value
    return str(value)


class AppState:
    """Разделяемое состояние сервера: путь к БД и фабрика соединений."""

    def __init__(self, db_path: str | Path | None = None):
        self.db_path = Path(db_path) if db_path else config.db_path()

    def connect(self):
        return db.connect(self.db_path)


class Handler(BaseHTTPRequestHandler):
    server_version = f"PotokQueue/{__version__}"
    state: AppState

    # ------------------------------------------------------------------ utils
    def log_message(self, fmt, *args):  # noqa: A003
        if self.path.startswith("/api/") and getattr(self.server, "quiet", False) is False:
            sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    def _send(self, status: int, body: bytes, content_type: str, extra_headers: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, status: int, payload, extra_headers: dict | None = None):
        body = json.dumps(payload, ensure_ascii=False, default=_json_default).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8", extra_headers)

    def error(self, status: int, message: str, code: str = "error"):
        self.json(status, {"ok": False, "error": {"code": code, "message": message}})

    def read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise queue.QueueError("Слишком большой запрос", "payload_too_large", 413)
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise queue.QueueError("Некорректный JSON", "bad_json", 400)
        if not isinstance(data, dict):
            raise queue.QueueError("Ожидался JSON-объект", "bad_json", 400)
        return data

    def token(self) -> str | None:
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        cookie = SimpleCookie()
        try:
            cookie.load(raw)
        except Exception:
            return None
        morsel = cookie.get(SESSION_COOKIE)
        return morsel.value if morsel else None

    def current_user(self, conn):
        return auth.user_by_token(conn, self.token())

    def set_session_cookie(self, token: str, max_age: int = config.SESSION_TTL_HOURS * 3600) -> dict:
        return {
            "Set-Cookie": f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}"
        }

    def clear_session_cookie(self) -> dict:
        return {"Set-Cookie": f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"}

    # ---------------------------------------------------------------- dispatch
    def do_GET(self):  # noqa: N802
        self._handle("GET")

    def do_HEAD(self):  # noqa: N802
        self._handle("GET")

    def do_POST(self):  # noqa: N802
        self._handle("POST")

    def do_PATCH(self):  # noqa: N802
        self._handle("PATCH")

    def do_DELETE(self):  # noqa: N802
        self._handle("DELETE")

    def _handle(self, method: str):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        try:
            if path.startswith("/api/"):
                self._api(method, path, query)
            else:
                self._static(path)
        except queue.QueueError as exc:
            self.error(exc.http_status, str(exc), exc.code)
        except BrokenPipeError:
            pass
        except Exception as exc:  # noqa: BLE001
            self.log_message("internal error: %r", exc)
            self.error(500, "Внутренняя ошибка сервера", "internal_error")

    # --------------------------------------------------------------- API routes
    def _api(self, method: str, path: str, query: dict):
        conn = self.state.connect()
        try:
            self._route_api(conn, method, path, query)
        finally:
            conn.close()

    def _route_api(self, conn, method: str, path: str, query: dict):
        if path == "/api/health" and method == "GET":
            return self.json(200, {"ok": True, "service": "potok-queue", "version": __version__})

        if path == "/api/services" and method == "GET":
            rows = conn.execute(
                "SELECT id, code, prefix, name, description, avg_minutes, active FROM services "
                "WHERE active = 1 ORDER BY sort_order, id"
            ).fetchall()
            return self.json(200, {"ok": True, "services": [dict(r) for r in rows]})

        if path == "/api/board" and method == "GET":
            return self._board(conn)

        if path == "/api/tickets" and method == "POST":
            body = self.read_json()
            try:
                service_id = int(body.get("service_id"))
            except (TypeError, ValueError):
                raise queue.QueueError("Не указана услуга", "service_required", 400)
            ticket = queue.create_ticket(conn, service_id, bool(body.get("priority")))
            ticket["position"] = queue.position_in_queue(conn, queue.get_ticket(conn, ticket["id"]))
            ticket["estimated_wait_minutes"] = queue.forecast_wait_minutes(conn, queue.get_ticket(conn, ticket["id"]))
            return self.json(201, {"ok": True, "ticket": ticket})

        m = re.fullmatch(r"/api/tickets/(\d+)", path)
        if m and method == "GET":
            ticket = queue.public_ticket_with_position(conn, int(m.group(1)))
            ticket["estimated_wait_minutes"] = queue.forecast_wait_minutes(conn, queue.get_ticket(conn, int(m.group(1))))
            return self.json(200, {"ok": True, "ticket": ticket})

        m = re.fullmatch(r"/api/tickets/(\d+)/cancel", path)
        if m and method == "POST":
            return self.json(200, {"ok": True, "ticket": queue.cancel_ticket(conn, int(m.group(1)))})

        if path == "/api/auth/login" and method == "POST":
            body = self.read_json()
            try:
                token, user = auth.login(conn, str(body.get("username", "")), str(body.get("password", "")))
            except auth.AuthError as exc:
                raise queue.QueueError(str(exc), "bad_credentials", 401)
            return self.json(200, {"ok": True, "user": user}, self.set_session_cookie(token))

        if path == "/api/auth/logout" and method == "POST":
            token = self.token()
            if token:
                auth.logout(conn, token)
            return self.json(200, {"ok": True}, self.clear_session_cookie())

        if path == "/api/auth/me" and method == "GET":
            user = self.current_user(conn)
            if user is None:
                return self.json(401, {"ok": False, "error": {"code": "unauthorized", "message": "Требуется вход"}})
            return self.json(200, {"ok": True, "user": user})

        if path == "/api/operator/window" and method == "GET":
            user = self._require_operator(conn)
            return self._operator_window(conn, user)

        if path == "/api/operator/call" and method == "POST":
            user = self._require_operator(conn)
            body = self.read_json()
            only = body.get("service_id")
            try:
                if only is not None:
                    only = int(only)
            except (TypeError, ValueError):
                only = None
            ticket = queue.call_next(conn, user["window_id"], user["id"], only)
            ticket["estimated_wait_minutes"] = queue.forecast_wait_minutes(conn, queue.get_ticket(conn, ticket["id"]))
            return self.json(200, {"ok": True, "ticket": ticket})

        m = re.fullmatch(r"/api/operator/tickets/(\d+)/(start|complete|skip)", path)
        if m and method == "POST":
            user = self._require_operator(conn)
            ticket_id = int(m.group(1))
            action = m.group(2)
            if action == "start":
                ticket = queue.start_service(conn, ticket_id, user["id"])
            elif action == "complete":
                body = self.read_json()
                ticket = queue.complete_service(conn, ticket_id, user["id"], str(body.get("note", "")))
            else:
                ticket = queue.skip_ticket(conn, ticket_id, user["id"])
            return self.json(200, {"ok": True, "ticket": ticket})

        if path.startswith("/api/stats") and method == "GET":
            self._require_role(conn, "admin")
            date = (query.get("date") or [None])[0]
            return self.json(200, {"ok": True, "stats": queue.stats(conn, date)})

        if path == "/api/admin/users":
            self._require_role(conn, "admin")
            if method == "GET":
                rows = conn.execute(
                    "SELECT id, username, full_name, role, window_id, active, created_at FROM users ORDER BY id"
                ).fetchall()
                return self.json(200, {"ok": True, "users": [dict(r) for r in rows]})
            if method == "POST":
                body = self.read_json()
                return self._admin_create_user(conn, body)
        m = re.fullmatch(r"/api/admin/users/(\d+)", path)
        if m and method == "PATCH":
            self._require_role(conn, "admin")
            return self._admin_update_user(conn, int(m.group(1)), self.read_json())
        if path == "/api/admin/services" and method in ("GET", "POST"):
            self._require_role(conn, "admin")
            if method == "GET":
                rows = conn.execute("SELECT * FROM services ORDER BY sort_order, id").fetchall()
                return self.json(200, {"ok": True, "services": [dict(r) for r in rows]})
            return self._admin_create_service(conn, self.read_json())
        if path == "/api/admin/windows" and method == "GET":
            self._require_role(conn, "admin")
            rows = conn.execute("SELECT * FROM windows ORDER BY id").fetchall()
            return self.json(200, {"ok": True, "windows": [dict(r) for r in rows]})

        return self.error(404, "Маршрут не найден", "not_found")

    # ------------------------------------------------------------------ guards
    def _require_operator(self, conn) -> dict:
        user = self.current_user(conn)
        if user is None:
            raise queue.QueueError("Требуется вход", "unauthorized", 401)
        if user["role"] not in ("admin", "operator"):
            raise queue.QueueError("Недостаточно прав", "forbidden", 403)
        if not user["window_id"]:
            raise queue.QueueError("За учётной записью не закреплено окно", "no_window", 409)
        return user

    def _require_role(self, conn, role: str) -> dict:
        user = self.current_user(conn)
        if user is None:
            raise queue.QueueError("Требуется вход", "unauthorized", 401)
        if user["role"] != role:
            raise queue.QueueError("Недостаточно прав", "forbidden", 403)
        return user

    # ---------------------------------------------------------------- handlers
    def _board(self, conn):
        date = db.today_iso()
        windows = []
        for w in conn.execute("SELECT * FROM windows WHERE active = 1 ORDER BY id"):
            current = queue.called_ticket_for_window(conn, w["id"])
            windows.append({
                "id": w["id"],
                "number": w["number"],
                "title": w["title"],
                "current": {
                    "id": current["id"], "number": current["number"], "status": current["status"],
                    "service_name": current["service_name"],
                } if current else None,
                "services": [{"id": s["id"], "name": s["name"], "prefix": s["prefix"]}
                             for s in queue.window_services(conn, w["id"])],
            })
        waiting = [dict(r) for r in conn.execute(
            "SELECT t.id, t.number, t.priority, t.status, t.created_at, s.name AS service_name, s.prefix "
            "FROM tickets t JOIN services s ON s.id = t.service_id "
            "WHERE t.ticket_date = ? AND t.status = 'waiting' "
            "ORDER BY t.priority DESC, t.created_at, t.id", (date,)
        )]
        for item in waiting:
            item["priority"] = bool(item["priority"])
        recent = [dict(r) for r in conn.execute(
            "SELECT t.number, t.status, t.finished_at, s.name AS service_name "
            "FROM tickets t JOIN services s ON s.id = t.service_id "
            "WHERE t.ticket_date = ? AND t.status IN ('served', 'skipped') "
            "ORDER BY t.finished_at DESC LIMIT 8", (date,)
        )]
        return self.json(200, {
            "ok": True, "date": date, "windows": windows, "waiting": waiting,
            "recent": recent, "waiting_count": len(waiting),
        })

    def _operator_window(self, conn, user):
        date = db.today_iso()
        current = queue.called_ticket_for_window(conn, user["window_id"])
        waiting = []
        allowed = sorted(s["id"] for s in queue.window_services(conn, user["window_id"]))
        if allowed:
            marks = ",".join("?" * len(allowed))
            for t in conn.execute(
                "SELECT t.id, t.number, t.priority, t.created_at, s.name AS service_name, s.prefix "
                "FROM tickets t JOIN services s ON s.id = t.service_id "
                f"WHERE t.ticket_date = ? AND t.status = 'waiting' AND t.service_id IN ({marks}) "
                "ORDER BY t.priority DESC, t.created_at, t.id", [date, *allowed]
            ):
                waiting.append({"id": t["id"], "number": t["number"], "priority": bool(t["priority"]),
                                "service_name": t["service_name"], "created_at": t["created_at"]})
        return self.json(200, {
            "ok": True,
            "user": user,
            "date": date,
            "window": {"id": user["window_id"]},
            "current": queue.public_ticket_with_position(conn, current["id"]) if current else None,
            "waiting": waiting,
            "waiting_count": len(waiting),
            "services": [{"id": s["id"], "name": s["name"], "prefix": s["prefix"]}
                         for s in queue.window_services(conn, user["window_id"])],
        })

    def _admin_create_user(self, conn, body: dict):
        username = str(body.get("username", "")).strip()
        full_name = str(body.get("full_name", "")).strip() or username
        password = str(body.get("password", ""))
        role = str(body.get("role", "operator"))
        if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username):
            raise queue.QueueError("Имя пользователя: 3–32 символа (латиница, цифры, _ . -)", "bad_username", 422)
        if len(password) < 6:
            raise queue.QueueError("Пароль должен содержать не менее 6 символов", "weak_password", 422)
        if role not in ("admin", "operator"):
            raise queue.QueueError("Недопустимая роль", "bad_role", 422)
        if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
            raise queue.QueueError("Пользователь уже существует", "user_exists", 409)
        window_id = body.get("window_id")
        if window_id is not None:
            window_id = int(window_id)
            if not conn.execute("SELECT 1 FROM windows WHERE id = ?", (window_id,)).fetchone():
                raise queue.QueueError("Окно не найдено", "window_not_found", 422)
        conn.execute(
            "INSERT INTO users (username, full_name, password_hash, role, window_id, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (username, full_name[:120], auth.hash_password(password), role, window_id, db.now_iso()),
        )
        return self.json(201, {"ok": True})

    def _admin_update_user(self, conn, user_id: int, body: dict):
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            raise queue.QueueError("Пользователь не найден", "user_not_found", 404)
        if "full_name" in body:
            conn.execute("UPDATE users SET full_name = ? WHERE id = ?", (str(body["full_name"]).strip()[:120], user_id))
        if "active" in body:
            active = 1 if body["active"] else 0
            if user_id == 1 and not active:
                raise queue.QueueError("Нельзя отключить встроенного администратора", "protected_user", 409)
            conn.execute("UPDATE users SET active = ? WHERE id = ?", (active, user_id))
            if not active:
                conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        if "window_id" in body and body["window_id"] is not None:
            conn.execute("UPDATE users SET window_id = ? WHERE id = ?", (int(body["window_id"]), user_id))
        if "password" in body:
            password = str(body["password"])
            if len(password) < 6:
                raise queue.QueueError("Пароль должен содержать не менее 6 символов", "weak_password", 422)
            conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (auth.hash_password(password), user_id))
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        return self.json(200, {"ok": True})

    def _admin_create_service(self, conn, body: dict):
        try:
            name = str(body.get("name", "")).strip()
            prefix = str(body.get("prefix", "")).strip().upper()
            code = str(body.get("code", "")).strip()
            avg = int(body.get("avg_minutes", 10))
        except (TypeError, ValueError):
            raise queue.QueueError("Некорректные данные услуги", "bad_service", 422)
        if not name or not re.fullmatch(r"[A-ZА-Я]", prefix) or not code:
            raise queue.QueueError("Укажите название, код и односимвольный префикс", "bad_service", 422)
        if not 1 <= avg <= 240:
            raise queue.QueueError("Средняя длительность: от 1 до 240 минут", "bad_service", 422)
        try:
            cur = conn.execute(
                "INSERT INTO services (code, prefix, name, description, avg_minutes, sort_order) VALUES (?, ?, ?, ?, ?, ?)",
                (code, prefix, name[:160], str(body.get("description", ""))[:300], avg,
                 int(body.get("sort_order", 99))),
            )
        except Exception as exc:  # noqa: BLE001
            raise queue.QueueError(f"Не удалось добавить услугу: {exc}", "service_conflict", 409)
        return self.json(201, {"ok": True, "id": cur.lastrowid})

    # ------------------------------------------------------------------ static
    def _static(self, path: str):
        if path == "/":
            path = "/index.html"
        rel = path.lstrip("/")
        if ".." in rel or "\\" in rel or rel.startswith("."):
            return self.error(404, "Файл не найден", "not_found")
        root = config.WEB_DIR.resolve()
        target = (root / rel).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            return self.error(404, "Файл не найден", "not_found")
        if not target.is_file():
            target = root / "index.html" if "." not in Path(rel).name else None
        if target is None or not target.is_file():
            return self.error(404, "Файл не найден", "not_found")
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        self._send(200, target.read_bytes(), ctype)


def create_server(host: str | None = None, port: int | None = None, db_path: str | Path | None = None,
                  quiet: bool = False) -> ThreadingHTTPServer:
    state = AppState(db_path)
    if not state.db_path.exists():
        db.init_db(state.db_path)
    else:
        conn = state.connect()
        try:
            if db.schema_version(conn) is None:
                db.apply_schema(conn)
            db.seed_reference(conn)
            db.prune_expired_sessions(conn)
        finally:
            conn.close()

    class BoundHandler(Handler):
        pass

    BoundHandler.state = state
    httpd = ThreadingHTTPServer((host or config.host(), port if port is not None else config.port()), BoundHandler)
    httpd.daemon_threads = True
    httpd.quiet = quiet
    return httpd


def main(argv: list[str] | None = None):
    import argparse

    parser = argparse.ArgumentParser(description="Электронная очередь «Поток» — веб-сервер")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--db", default=None)
    parser.add_argument("--init-db", action="store_true", help="создать БД и выйти")
    parser.add_argument("--reset-db", action="store_true", help="пересоздать БД с демо-данными и выйти")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    if args.reset_db:
        p = db.init_db(args.db, reset=True)
        print(f"База данных пересоздана: {p}")
        return 0
    if args.init_db:
        p = db.init_db(args.db)
        print(f"База данных готова: {p}")
        return 0

    httpd = create_server(args.host, args.port, args.db, args.quiet)
    host, port = httpd.server_address[:2]
    print(f"«Поток» запущен: http://{host}:{port}/")
    print("Остановка: Ctrl+C")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nСервер остановлен")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
