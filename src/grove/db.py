"""One serialized SQLite connection; short transactions, never hold across tools."""
import contextlib
import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = '''
CREATE TABLE IF NOT EXISTS run_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS branches(
 branch_id TEXT PRIMARY KEY, group_id TEXT NOT NULL, origin TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending', selected_attempt_id TEXT,
 started_at REAL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS steps(
 step_id INTEGER PRIMARY KEY, branch_id TEXT NOT NULL REFERENCES branches(branch_id),
 stage TEXT NOT NULL, step_num INTEGER NOT NULL, status TEXT NOT NULL,
 error_summary TEXT, started_at REAL, finished_at REAL,
 UNIQUE(branch_id,stage,step_num));
CREATE TABLE IF NOT EXISTS attempts(
 attempt_id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL,
 step_id INTEGER NOT NULL REFERENCES steps(step_id), branch_id TEXT NOT NULL,
 stage TEXT NOT NULL, commit_hash TEXT NOT NULL, source_sha256 TEXT NOT NULL,
 output_sha256 TEXT, status TEXT NOT NULL, phase TEXT NOT NULL,
 score REAL, official_id INTEGER UNIQUE, metrics_json TEXT, summary TEXT,
 evidence_dir TEXT NOT NULL, deadline REAL NOT NULL, independently_executed INTEGER DEFAULT 0,
 feedback_read INTEGER DEFAULT 0, created_at REAL NOT NULL, finished_at REAL);
CREATE TABLE IF NOT EXISTS decisions(
 decision_id INTEGER PRIMARY KEY, stage TEXT NOT NULL, scope TEXT NOT NULL,
 round_num INTEGER NOT NULL, keep_json TEXT NOT NULL, requested_json TEXT NOT NULL,
 scheduled_json TEXT NOT NULL, deferred_json TEXT NOT NULL, finished INTEGER NOT NULL,
 created_at REAL NOT NULL, UNIQUE(stage,scope,round_num));
CREATE TABLE IF NOT EXISTS sessions(
 role TEXT PRIMARY KEY, path TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS agent_runs(
 run_id TEXT PRIMARY KEY, stage TEXT NOT NULL, branch_id TEXT, status TEXT NOT NULL,
 exit_code INTEGER, error_kind TEXT, tokens_in INTEGER DEFAULT 0,
 tokens_cached INTEGER DEFAULT 0, tokens_out INTEGER DEFAULT 0, cost_usd REAL,
 log_dir TEXT NOT NULL, started_at REAL NOT NULL, finished_at REAL);
CREATE TABLE IF NOT EXISTS processes(
 pid INTEGER PRIMARY KEY, identity TEXT NOT NULL, role TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS clock_pauses(
 pause_id INTEGER PRIMARY KEY, start_wall REAL NOT NULL, end_wall REAL);
'''


class DB:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript('PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA foreign_keys=ON; PRAGMA busy_timeout=10000;'+SCHEMA)

    @contextlib.contextmanager
    def transaction(self):
        with self.lock:
            self.conn.execute('BEGIN IMMEDIATE')
            try:
                yield self.conn
                self.conn.execute('COMMIT')
            except BaseException:
                self.conn.execute('ROLLBACK'); raise

    def execute(self, sql, params=()):
        with self.lock: return self.conn.execute(sql, params).lastrowid

    def rows(self, sql, params=()):
        with self.lock: return [dict(row) for row in self.conn.execute(sql, params)]

    def one(self, sql, params=()):
        rows = self.rows(sql, params)
        return rows[0] if rows else None

    def get(self, key, default=None):
        row = self.one('SELECT value FROM run_meta WHERE key=?', (key,))
        return json.loads(row['value']) if row else default

    def put(self, key, value):
        self.execute('INSERT INTO run_meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                     (key, json.dumps(value, allow_nan=False)))

    def deadline(self, name, now, seconds, cap):
        with self.transaction() as conn:
            row = conn.execute('SELECT value FROM run_meta WHERE key=?', (name,)).fetchone()
            if row: return json.loads(row[0])
            value = min(now+seconds, cap)
            conn.execute('INSERT INTO run_meta VALUES(?,?)', (name, json.dumps(value)))
            return value

    def best(self, branch=None, direction='maximize'):
        predicate = 'AND branch_id=?' if branch else ''
        order = 'DESC' if direction == 'maximize' else 'ASC'
        return self.one(f"SELECT * FROM attempts WHERE status='succeeded' AND score IS NOT NULL {predicate} ORDER BY score {order},created_at LIMIT 1", (branch,) if branch else ())

    def new_step(self, branch, stage, reservation=None):
        with self.transaction() as conn:
            if reservation:
                old=conn.execute('SELECT value FROM run_meta WHERE key=?',('step/'+reservation,)).fetchone()
                if old: return json.loads(old[0])
            n = conn.execute('SELECT COALESCE(MAX(step_num),0)+1 FROM steps WHERE branch_id=? AND stage=?', (branch,stage)).fetchone()[0]
            cursor = conn.execute('INSERT INTO steps(branch_id,stage,step_num,status) VALUES(?,?,?,?)', (branch,stage,n,'planned'))
            if reservation:
                conn.execute('INSERT INTO run_meta VALUES(?,?)',('step/'+reservation,json.dumps(cursor.lastrowid)))
            return cursor.lastrowid

    def session(self, role, path):
        self.execute('INSERT OR IGNORE INTO sessions(role,path) VALUES(?,?)', (role,str(path)))
        return self.one('SELECT * FROM sessions WHERE role=?', (role,))

    def accounting(self):
        return self.rows('''SELECT stage,COUNT(*) calls,SUM(tokens_in) tokens_in,
            SUM(tokens_cached) tokens_cached,SUM(tokens_out) tokens_out,
            SUM(cost_usd) known_cost_usd,SUM(cost_usd IS NULL) unknown_cost_calls
            FROM agent_runs GROUP BY stage''')

    def close(self):
        self.conn.close()
