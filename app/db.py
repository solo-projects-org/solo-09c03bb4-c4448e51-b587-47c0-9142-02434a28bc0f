"""SQLite 连接管理与表结构。

设计要点：
- 每个请求一个连接（flask.g），isolation_level=None 进入自动提交模式，
  所有写操作由代码显式 BEGIN IMMEDIATE / COMMIT / ROLLBACK 控制，便于保证
  “退回整笔、不落任何数据”。
- 版本号（versions.id）全局单调递增；写事务都很短，靠 SQLite 串行化。
- 每个卷型一把内存锁（单进程部署），换表重算只阻塞本卷型，其他卷型的
  报送/发布不受影响。
"""
import os
import sqlite3
import threading

from flask import current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS mapping_versions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    paper_type    TEXT NOT NULL,
    uploaded_at   TEXT NOT NULL,
    filename      TEXT,
    active        INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS mapping_rows (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    mapping_version_id INTEGER NOT NULL REFERENCES mapping_versions(id),
    paper_qno          TEXT NOT NULL,
    paper_option       TEXT NOT NULL,
    bank_qno           TEXT NOT NULL,
    bank_option        TEXT NOT NULL,
    UNIQUE (mapping_version_id, paper_qno, paper_option)
);
CREATE TABLE IF NOT EXISTS reports (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    site         TEXT NOT NULL,
    paper_type   TEXT NOT NULL,
    submitted_at TEXT NOT NULL,
    filename     TEXT
);
CREATE TABLE IF NOT EXISTS report_rows (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id    INTEGER NOT NULL REFERENCES reports(id),
    paper_qno    TEXT NOT NULL,
    paper_option TEXT NOT NULL,
    count        INTEGER NOT NULL
);
-- 同一考点同一卷型只有一行：指向最后生效的那次报送（重报即整表替换）。
CREATE TABLE IF NOT EXISTS effective_reports (
    site       TEXT NOT NULL,
    paper_type TEXT NOT NULL,
    report_id  INTEGER NOT NULL REFERENCES reports(id),
    PRIMARY KEY (site, paper_type)
);
-- 每个卷型最近一次重算出的“按题库题号/选项”的贡献与警告，发布版本时直接汇总。
CREATE TABLE IF NOT EXISTS paper_state (
    paper_type        TEXT PRIMARY KEY,
    mapping_version_id INTEGER,
    contribution_json TEXT NOT NULL DEFAULT '[]',
    warnings_json     TEXT NOT NULL DEFAULT '[]',
    computed_at       TEXT
);
-- 每次成功提交/换表发布一行：当时的汇总 CSV 快照，下载时直接取用、不重算。
CREATE TABLE IF NOT EXISTS versions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at     TEXT NOT NULL,
    trigger_type   TEXT NOT NULL,           -- 'submission' | 'mapping'
    trigger_detail TEXT NOT NULL,           -- JSON
    csv_text       TEXT NOT NULL,
    meta_json      TEXT NOT NULL,
    warnings_json  TEXT NOT NULL DEFAULT '[]'
);
-- 每个已发布版本的“卷型列清单”（顺序与该版汇总 CSV 表头一致）。
-- 按需查题时与该题记录一起读取，不再解析整版 CSV。
CREATE TABLE IF NOT EXISTS version_paper_types (
    version_id         INTEGER NOT NULL REFERENCES versions(id),
    paper_type         TEXT NOT NULL,
    ordinal            INTEGER NOT NULL,
    mapping_version_id INTEGER,
    PRIMARY KEY (version_id, paper_type)
) WITHOUT ROWID;
-- 每个已发布版本、每道题库题号一行“题级汇总记录”：
-- payload_json = {"bank_qno":..,"options":[{"bank_option":..,"total_count":..,"counts":{卷型:人数}}]}
-- 发布时在发布事务内一次性写入（含无人作答选项与新卷型的 0 列）；
-- 记录按版本不可变：发布新版本只插入新 version_id 的行，绝不重写历史版本的查询记录。
CREATE TABLE IF NOT EXISTS question_records (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id   INTEGER NOT NULL REFERENCES versions(id),
    bank_qno     TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    UNIQUE (version_id, bank_qno)
);
-- 首页按需查题的访问留痕（仅追加；发布流程不读不写此表）。
CREATE TABLE IF NOT EXISTS query_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id INTEGER NOT NULL,
    bank_qno   TEXT NOT NULL,
    queried_at TEXT NOT NULL,
    user_agent TEXT
);
CREATE INDEX IF NOT EXISTS idx_query_log_bank_qno ON query_log(bank_qno, id);
"""


class PaperLockRegistry:
    """按卷型划分的互斥锁注册表（单进程内有效）。"""

    def __init__(self):
        self._guard = threading.Lock()
        self._locks = {}

    def get(self, paper_type):
        with self._guard:
            lock = self._locks.get(paper_type)
            if lock is None:
                lock = threading.Lock()
                self._locks[paper_type] = lock
            return lock


def get_db():
    if "db" not in g:
        path = current_app.config["DATABASE"]
        directory = os.path.dirname(os.path.abspath(path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        conn = sqlite3.connect(path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 30000")
        conn.execute("PRAGMA journal_mode = WAL")
        g.db = conn
    return g.db


def close_db(_exc=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_schema():
    conn = get_db()
    conn.executescript(SCHEMA)


def init_app(app):
    app.teardown_appcontext(close_db)
    app.extensions["paper_locks"] = PaperLockRegistry()
