"""SQLite storage for parcels and seen email messages."""
import sqlite3
import time
from pathlib import Path

DB_PATH = Path(__file__).parent / "parcels.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS parcels (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    key           TEXT UNIQUE NOT NULL,   -- tracking number or message-derived key
    carrier       TEXT,                    -- DHL, Royal Mail, Evri, ...
    tracking      TEXT,
    retailer      TEXT,                    -- shop the order came from
    status        TEXT DEFAULT 'ordered',  -- ordered|shipped|out_for_delivery|delivered|ready_for_pickup|collected
    location      TEXT,                    -- where it is delivered to / held at
    pickup_code   TEXT,
    pickup_url    TEXT,
    qr_url        TEXT,
    track_url     TEXT,
    stops_away    INTEGER,                 -- "how many doors away", if a tracker reports it
    eta           TEXT,
    international INTEGER DEFAULT 0,
    ordered_at    TEXT,                    -- date of first email about it (YYYY-MM-DD)
    gmail_ids     TEXT DEFAULT '',        -- comma-separated Gmail message ids to archive on collection
    collected_at  TEXT,
    subject       TEXT,                    -- subject of the first email, usually names the item
    done          INTEGER DEFAULT 0,
    last_reminded REAL DEFAULT 0,
    updated_at    REAL
);
CREATE TABLE IF NOT EXISTS seen_messages (
    msg_id TEXT PRIMARY KEY,
    seen_at REAL
);
"""

# Columns added after the first version; applied to existing databases too.
MIGRATIONS = {
    "international": "INTEGER DEFAULT 0",
    "ordered_at": "TEXT",
    "gmail_ids": "TEXT DEFAULT ''",
    "collected_at": "TEXT",
    "subject": "TEXT",
}


def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    have = {r["name"] for r in conn.execute("PRAGMA table_info(parcels)")}
    for col, decl in MIGRATIONS.items():
        if col not in have:
            conn.execute(f"ALTER TABLE parcels ADD COLUMN {col} {decl}")
    conn.commit()
    return conn


def upsert_parcel(conn, key, **fields):
    """Insert or update a parcel. None values never overwrite; gmail_ids accumulate."""
    fields = {k: v for k, v in fields.items() if v is not None}
    row = conn.execute("SELECT * FROM parcels WHERE key = ?", (key,)).fetchone()
    if row is not None and "gmail_ids" in fields:
        existing = [i for i in (row["gmail_ids"] or "").split(",") if i]
        new = [i for i in fields["gmail_ids"].split(",") if i and i not in existing]
        fields["gmail_ids"] = ",".join(existing + new)
    fields["updated_at"] = time.time()
    if row is None:
        cols = ["key"] + list(fields)
        vals = [key] + list(fields.values())
        conn.execute(
            f"INSERT INTO parcels ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
            vals,
        )
    else:
        sets = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE parcels SET {sets} WHERE id = ?", [*fields.values(), row["id"]])
    conn.commit()
    return conn.execute("SELECT * FROM parcels WHERE key = ?", (key,)).fetchone()


def list_parcels(conn, include_done=False):
    q = "SELECT * FROM parcels"
    if not include_done:
        q += " WHERE done = 0"
    return conn.execute(q + " ORDER BY COALESCE(ordered_at, '') DESC, updated_at DESC").fetchall()


def get_parcel(conn, parcel_id):
    return conn.execute("SELECT * FROM parcels WHERE id = ?", (parcel_id,)).fetchone()


def mark_done(conn, parcel_id, collected_on):
    conn.execute(
        "UPDATE parcels SET done = 1, status = 'collected', collected_at = ?, updated_at = ? WHERE id = ?",
        (collected_on, time.time(), parcel_id),
    )
    conn.commit()


def pickups_due(conn, every_seconds):
    """Parcels waiting for pickup that haven't been reminded recently."""
    cutoff = time.time() - every_seconds
    return conn.execute(
        "SELECT * FROM parcels WHERE done = 0 AND status = 'ready_for_pickup' AND last_reminded < ?",
        (cutoff,),
    ).fetchall()


def mark_reminded(conn, parcel_id):
    conn.execute("UPDATE parcels SET last_reminded = ? WHERE id = ?", (time.time(), parcel_id))
    conn.commit()


def is_seen(conn, msg_id):
    return conn.execute("SELECT 1 FROM seen_messages WHERE msg_id = ?", (msg_id,)).fetchone() is not None


def mark_seen(conn, msg_id):
    conn.execute("INSERT OR IGNORE INTO seen_messages (msg_id, seen_at) VALUES (?, ?)",
                 (msg_id, time.time()))
    conn.commit()
