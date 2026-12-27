-- Схема базы данных электронной очереди «Поток» (SQLite 3)
-- Используется для создания БД с нуля (см. db.py: init_db).

CREATE TABLE IF NOT EXISTS services (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    code          TEXT    NOT NULL UNIQUE,
    prefix        TEXT    NOT NULL UNIQUE,
    name          TEXT    NOT NULL,
    description   TEXT    NOT NULL DEFAULT '',
    avg_minutes   INTEGER NOT NULL DEFAULT 10 CHECK (avg_minutes BETWEEN 1 AND 240),
    active        INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    sort_order    INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS windows (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    number   TEXT    NOT NULL UNIQUE,
    title    TEXT    NOT NULL,
    active   INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS window_services (
    window_id  INTEGER NOT NULL REFERENCES windows(id)  ON DELETE CASCADE,
    service_id INTEGER NOT NULL REFERENCES services(id) ON DELETE CASCADE,
    PRIMARY KEY (window_id, service_id)
);

CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT    NOT NULL UNIQUE,
    full_name     TEXT    NOT NULL,
    password_hash TEXT    NOT NULL,
    role          TEXT    NOT NULL CHECK (role IN ('admin', 'operator')),
    window_id     INTEGER REFERENCES windows(id) ON DELETE SET NULL,
    active        INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at    TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token      TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tickets (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    service_id   INTEGER NOT NULL REFERENCES services(id),
    number       TEXT    NOT NULL,
    ticket_date  TEXT    NOT NULL,
    seq          INTEGER NOT NULL,
    priority     INTEGER NOT NULL DEFAULT 0 CHECK (priority IN (0, 1)),
    status       TEXT    NOT NULL DEFAULT 'waiting'
                 CHECK (status IN ('waiting', 'called', 'in_service', 'served', 'skipped', 'cancelled')),
    created_at   TEXT    NOT NULL,
    called_at    TEXT,
    started_at   TEXT,
    finished_at  TEXT,
    window_id    INTEGER REFERENCES windows(id) ON DELETE SET NULL,
    operator_id  INTEGER REFERENCES users(id) ON DELETE SET NULL,
    note         TEXT    NOT NULL DEFAULT '',
    UNIQUE (ticket_date, number),
    UNIQUE (service_id, ticket_date, seq)
);

CREATE INDEX IF NOT EXISTS idx_tickets_status_queue
    ON tickets (status, priority DESC, created_at, id);
CREATE INDEX IF NOT EXISTS idx_tickets_service_date
    ON tickets (service_id, ticket_date);
CREATE INDEX IF NOT EXISTS idx_tickets_ticket_date
    ON tickets (ticket_date);

CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
