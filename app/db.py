"""База SQLite: схема, подключение, служебные функции."""
import json
import sqlite3
from datetime import datetime, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS channels (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    tg_id INTEGER,
    title TEXT,
    kind TEXT,
    subscribers INTEGER,
    active INTEGER NOT NULL DEFAULT 1,
    added_at TEXT NOT NULL,
    collected_at TEXT,
    history_days INTEGER,
    history_loaded INTEGER NOT NULL DEFAULT 0,
    private INTEGER NOT NULL DEFAULT 0,
    peer TEXT,
    reread INTEGER NOT NULL DEFAULT 0,
    parent_id INTEGER REFERENCES channels(id) ON DELETE CASCADE,
    error TEXT
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    channel_id INTEGER NOT NULL REFERENCES channels(id) ON DELETE CASCADE,
    msg_id INTEGER NOT NULL,
    date TEXT NOT NULL,
    text TEXT NOT NULL,
    author TEXT,
    author_username TEXT,
    author_name TEXT,
    views INTEGER,
    forwards INTEGER,
    replies INTEGER,
    reactions INTEGER,
    reactions_detail TEXT,
    clean_text TEXT,
    key_text TEXT,
    cluster_id INTEGER,
    UNIQUE (channel_id, msg_id)
);
CREATE INDEX IF NOT EXISTS idx_messages_date ON messages(date);
CREATE INDEX IF NOT EXISTS idx_messages_author ON messages(author);

CREATE TABLE IF NOT EXISTS snapshots (
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    taken_at TEXT NOT NULL,
    views INTEGER,
    forwards INTEGER,
    replies INTEGER,
    reactions INTEGER
);
CREATE INDEX IF NOT EXISTS idx_snapshots_message ON snapshots(message_id);

CREATE TABLE IF NOT EXISTS message_topics (
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    topic TEXT NOT NULL,
    score REAL NOT NULL,
    source TEXT,
    PRIMARY KEY (message_id, topic)
);
CREATE INDEX IF NOT EXISTS idx_message_topics_topic ON message_topics(topic);

CREATE TABLE IF NOT EXISTS message_reactions (
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    reaction TEXT NOT NULL,
    cnt INTEGER NOT NULL,
    PRIMARY KEY (message_id, reaction)
);
CREATE INDEX IF NOT EXISTS idx_message_reactions_reaction ON message_reactions(reaction);

CREATE TABLE IF NOT EXISTS hidden_words (
    phrase TEXT PRIMARY KEY,
    added_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS custom_emoji (
    document_id TEXT PRIMARY KEY,
    alt TEXT
);

CREATE TABLE IF NOT EXISTS message_labels (
    message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    topic TEXT NOT NULL,
    labeled_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dialogs (
    tg_id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    username TEXT,
    kind TEXT NOT NULL,
    peer TEXT NOT NULL,
    members INTEGER,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS keywords (
    id INTEGER PRIMARY KEY,
    phrase TEXT NOT NULL UNIQUE,
    n INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS message_keywords (
    message_id INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    keyword_id INTEGER NOT NULL REFERENCES keywords(id) ON DELETE CASCADE,
    cnt INTEGER NOT NULL,
    PRIMARY KEY (message_id, keyword_id)
);
CREATE INDEX IF NOT EXISTS idx_message_keywords_keyword ON message_keywords(keyword_id);

CREATE TABLE IF NOT EXISTS clusters (
    id INTEGER PRIMARY KEY,
    label TEXT NOT NULL,
    label_source TEXT NOT NULL,
    terms TEXT NOT NULL,
    size INTEGER NOT NULL,
    samples TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trends (
    id INTEGER PRIMARY KEY,
    computed_at TEXT NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL,
    probability REAL NOT NULL,
    mentions INTEGER NOT NULL,
    base_mentions REAL NOT NULL,
    mention_growth REAL,
    er REAL,
    base_er REAL,
    er_growth REAL,
    influencers INTEGER NOT NULL,
    base_influencers REAL NOT NULL,
    series TEXT NOT NULL,
    justification TEXT NOT NULL,
    source TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trends_computed ON trends(computed_at);

CREATE TABLE IF NOT EXISTS llm_cache (
    key TEXT PRIMARY KEY,
    response TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""

TIME_FMT = "%Y-%m-%dT%H:%M:%S"


def utcnow():
    return datetime.now(timezone.utc).replace(microsecond=0)


def to_str(dt):
    """Время хранится в базе строкой в UTC без часового пояса."""
    return dt.astimezone(timezone.utc).strftime(TIME_FMT)


def from_str(value):
    return datetime.strptime(value, TIME_FMT).replace(tzinfo=timezone.utc)


def connect():
    con = sqlite3.connect(config.DB_PATH, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def init():
    con = connect()
    con.execute("PRAGMA journal_mode = WAL")
    con.executescript(SCHEMA)
    migrate(con)
    con.commit()
    con.close()


def migrate(con):
    """Добавляет новые колонки в базу, созданную прошлой версией приложения."""
    def columns(table):
        return {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}

    if "history_days" not in columns("channels"):
        con.execute("ALTER TABLE channels ADD COLUMN history_days INTEGER")
        con.execute("ALTER TABLE channels ADD COLUMN history_loaded INTEGER NOT NULL DEFAULT 0")
        con.execute(
            "UPDATE channels SET history_days = ?, "
            "history_loaded = CASE WHEN collected_at IS NOT NULL THEN ? ELSE 0 END",
            (config.HISTORY_DAYS, config.HISTORY_DAYS),
        )
    if "private" not in columns("channels"):
        con.execute("ALTER TABLE channels ADD COLUMN private INTEGER NOT NULL DEFAULT 0")
        con.execute("ALTER TABLE channels ADD COLUMN peer TEXT")
        con.execute("ALTER TABLE channels ADD COLUMN reread INTEGER NOT NULL DEFAULT 0")
    if "parent_id" not in columns("channels"):
        con.execute("ALTER TABLE channels ADD COLUMN parent_id INTEGER REFERENCES channels(id) ON DELETE CASCADE")
    if "key_text" not in columns("messages"):
        con.execute("ALTER TABLE messages ADD COLUMN key_text TEXT")
    if "author_username" not in columns("messages"):
        con.execute("ALTER TABLE messages ADD COLUMN author_username TEXT")
        con.execute("ALTER TABLE messages ADD COLUMN author_name TEXT")
        con.execute("UPDATE channels SET reread = 1 WHERE kind = 'group'")
    if "source" not in columns("message_topics"):
        con.execute("ALTER TABLE message_topics ADD COLUMN source TEXT")
    if get_meta(con, "reactions_split") is None:
        rows = con.execute(
            "SELECT id, reactions_detail FROM messages WHERE reactions_detail IS NOT NULL"
        ).fetchall()
        batch = []
        for row in rows:
            for key, count in json.loads(row["reactions_detail"]).items():
                batch.append((row["id"], key, count))
        con.executemany(
            "INSERT OR REPLACE INTO message_reactions (message_id, reaction, cnt) VALUES (?, ?, ?)", batch)
        set_meta(con, "reactions_split", "1")

def get_meta(con, key, default=None):
    row = con.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(con, key, value):
    con.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
