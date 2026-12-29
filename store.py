"""SQLite storage for parcels, their email timeline, and seen email messages."""
import re
import sqlite3
import time
from datetime import date, timedelta
from pathlib import Path

import parse

DB_PATH = Path(__file__).parent / "parcels.db"

# Later statuses win. An old email arriving late (say, an order confirmation after
# the shipping notice) never moves a parcel backwards.
STATUS_RANK = {"ordered": 0, "shipped": 1, "out_for_delivery": 2, "ready_for_pickup": 3,
               "delivered": 4, "collected": 5}
# An email with no order or tracking number can join an open parcel ordered this many days earlier.
MATCH_DAYS = 30

SCHEMA = """
CREATE TABLE IF NOT EXISTS parcels (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    key           TEXT UNIQUE NOT NULL,   -- tracking number, order key, or message-derived key
    carrier       TEXT,                    -- DHL, Royal Mail, Evri, ...
    tracking      TEXT,
    aliases       TEXT DEFAULT '',         -- other tracking numbers for the same parcel, as ",A,B,"
    order_no      TEXT,                    -- shop's order number, if an email gave one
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
    gmail_ids     TEXT DEFAULT '',        -- comma-separated ids to archive on collection (gmail ids, outlook:<id>)
    collected_at  TEXT,
    subject       TEXT,                    -- subject of the first email, usually names the item
    done          INTEGER DEFAULT 0,
    last_reminded REAL DEFAULT 0,
    updated_at    REAL
);
CREATE TABLE IF NOT EXISTS parcel_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    parcel_id   INTEGER NOT NULL,
    msg_id      TEXT,
    email_date  TEXT,                      -- YYYY-MM-DD the email arrived
    subject     TEXT,
    status      TEXT,                      -- status this email reported, if any
    tracking    TEXT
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
    "order_no": "TEXT",
    "aliases": "TEXT DEFAULT ''",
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


def advance_status(old, new):
    """The status a parcel should have after an email reporting `new`."""
    if new is None:
        return old
    if old is None or STATUS_RANK.get(new, 0) >= STATUS_RANK.get(old, 0):
        return new
    return old


def _alias_list(text):
    return [a for a in (text or "").split(",") if a]


def _alias_text(items):
    """Stored as ",A,B," so a LIKE '%,A,%' lookup finds any one number exactly."""
    return "," + "".join(f"{a}," for a in items) if items else ""


def add_alias(conn, parcel_id, number):
    """Remember another tracking number for this parcel (e.g. the courier's international number)."""
    row = get_parcel(conn, parcel_id)
    if not number or number == row["tracking"]:
        return
    items = _alias_list(row["aliases"])
    if number in items:
        return
    conn.execute("UPDATE parcels SET aliases = ? WHERE id = ?", (_alias_text(items + [number]), parcel_id))
    conn.commit()


def find_match(conn, retailer, carrier, tracking, order_no, email_date, pickup_code=None, numbers=()):
    """The existing parcel that a new email belongs to.

    Returns (row, ambiguous). `row` is None if no parcel fits. `ambiguous` lists several
    open parcels that could all be it; in that case nothing is linked and the caller should ask.

    Order: same tracking number, then same order number from the same shop. Failing both,
    an open parcel from the same shop or courier, ordered within MATCH_DAYS before this email,
    with no conflicting tracking or order number. Only a single such candidate is linked."""
    for number in dict.fromkeys(n for n in [tracking, *numbers] if n):
        row = conn.execute(
            "SELECT * FROM parcels WHERE tracking = ? OR aliases LIKE ? ORDER BY done, id LIMIT 1",
            (number, f"%,{number},%")).fetchone()
        if row:
            return row, []
    if order_no and retailer:
        row = conn.execute(
            "SELECT * FROM parcels WHERE order_no = ? AND lower(retailer) = lower(?) ORDER BY done, id LIMIT 1",
            (order_no, retailer)).fetchone()
        if row:
            return row, []
    if pickup_code:
        row = conn.execute("SELECT * FROM parcels WHERE pickup_code = ? AND done = 0 ORDER BY id LIMIT 1",
                           (pickup_code,)).fetchone()
        if row:
            return row, []
    if not (retailer or carrier):
        return None, []
    earliest = (date.fromisoformat(email_date) - timedelta(days=MATCH_DAYS)).isoformat()
    candidates = []
    for row in conn.execute("SELECT * FROM parcels WHERE done = 0"):
        same_shop = bool(retailer and row["retailer"] and row["retailer"].lower() == retailer.lower())
        same_courier = bool(carrier and row["carrier"] and row["carrier"] == carrier)
        if not (same_shop or same_courier):
            continue
        if retailer and row["retailer"] and not same_shop:
            continue
        if carrier and row["carrier"] and not same_courier:
            continue
        if order_no and row["order_no"] and row["order_no"] != order_no:
            continue
        if tracking and row["tracking"] and row["tracking"] != tracking:
            continue
        if row["ordered_at"] and not (earliest <= row["ordered_at"] <= email_date):
            continue
        candidates.append(row)
    if len(candidates) == 1:
        return candidates[0], []
    return None, candidates


def save(conn, key, fields, row=None):
    """Insert a new parcel (row is None) or update an existing one. None values never overwrite;
    gmail_ids accumulate. Returns the stored row."""
    fields = {k: v for k, v in fields.items() if v is not None}
    if row is not None and "aliases" in fields:
        fields["aliases"] = _alias_text(list(dict.fromkeys(_alias_list(row["aliases"]) + _alias_list(fields["aliases"]))))
    if row is not None and "gmail_ids" in fields:
        existing = [i for i in (row["gmail_ids"] or "").split(",") if i]
        new = [i for i in fields["gmail_ids"].split(",") if i and i not in existing]
        fields["gmail_ids"] = ",".join(existing + new)
    fields["updated_at"] = time.time()
    if row is None:
        cols = ["key"] + list(fields)
        vals = [key] + list(fields.values())
        cur = conn.execute(
            f"INSERT INTO parcels ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", vals)
        parcel_id = cur.lastrowid
    else:
        sets = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE parcels SET {sets} WHERE id = ?", [*fields.values(), row["id"]])
        parcel_id = row["id"]
    conn.commit()
    return get_parcel(conn, parcel_id)


def _norm_subject(s):
    s = (s or "").strip().lower()
    while True:
        new = re.sub(r"^(re|fw|fwd|aw|wg)\s*:\s*", "", s)
        if new == s:
            return s
        s = new


def add_event(conn, parcel_id, msg_id, email_date, subject, status, tracking):
    """Record one email in a parcel's timeline. Forwarded copies of the same email
    (same subject, same status) are recorded once."""
    existing = list_events(conn, parcel_id)
    for e in existing:
        if _norm_subject(e["subject"]) == _norm_subject(subject) and e["status"] == status:
            return
    conn.execute(
        "INSERT INTO parcel_events (parcel_id, msg_id, email_date, subject, status, tracking) VALUES (?, ?, ?, ?, ?, ?)",
        (parcel_id, msg_id, email_date, subject, status, tracking))
    conn.commit()


def _effective_status(row):
    # Rows saved by the old parser could say "collected" without anyone collecting them.
    if row["status"] == "collected" and not row["done"]:
        return "shipped"
    return row["status"]


def merge_parcels(conn, keep_id, other_id):
    """Fold parcel `other_id` into `keep_id`: its emails, archive ids and known details move over,
    and the other row is deleted."""
    keep = get_parcel(conn, keep_id)
    other = get_parcel(conn, other_id)
    fields = {}
    for col in ("carrier", "retailer", "order_no", "tracking", "location", "pickup_code",
                "pickup_url", "qr_url", "track_url", "subject"):
        if keep[col] is None and other[col] is not None:
            fields[col] = other[col]
    if other["ordered_at"] and (not keep["ordered_at"] or other["ordered_at"] < keep["ordered_at"]):
        fields["ordered_at"] = other["ordered_at"]
    moved = _alias_list(keep["aliases"]) + _alias_list(other["aliases"])
    if other["tracking"] and other["tracking"] != keep["tracking"]:
        moved.append(other["tracking"])
    if moved:
        fields["aliases"] = _alias_text(list(dict.fromkeys(moved)))
    fields["status"] = advance_status(_effective_status(keep), _effective_status(other))
    fields["done"] = 1 if (keep["done"] or other["done"]) else 0
    conn.execute("UPDATE parcel_events SET parcel_id = ? WHERE parcel_id = ?", (keep_id, other_id))
    conn.execute("DELETE FROM parcels WHERE id = ?", (other_id,))
    conn.commit()
    save(conn, keep["key"], {**fields, "gmail_ids": other["gmail_ids"] or None}, row=keep)


def repair(conn):
    """One-off cleanup of rows saved before the matching and parsing fixes.
    Returns a list of plain-English notes about what changed."""
    notes = []
    # 1. An order number that was stored as a tracking number.
    for row in conn.execute("SELECT * FROM parcels WHERE tracking IS NOT NULL AND order_no IS NULL").fetchall():
        m = re.search(r"\border\s+(\d{6,})", row["subject"] or "", re.I)
        if m and m.group(1) == row["tracking"]:
            conn.execute("UPDATE parcels SET order_no = ?, tracking = NULL WHERE id = ?", (row["tracking"], row["id"]))
            notes.append(f"#{row['id']}: {row['tracking']} is an order number, not a tracking number; moved it.")
    conn.commit()
    # 2. A tracking number that was in the subject ("Package 0034…: …") but dropped at the time.
    for row in conn.execute("SELECT * FROM parcels WHERE tracking IS NULL AND subject IS NOT NULL").fetchall():
        m = parse.LABELLED_TRACKING_RE.search(row["subject"])
        if m and not m.group(1).isalpha():
            conn.execute("UPDATE parcels SET tracking = ? WHERE id = ?", (m.group(1).upper(), row["id"]))
            notes.append(f"#{row['id']}: took tracking number {m.group(1).upper()} from its subject.")
    conn.commit()
    # 3. Status re-read from the stored subject, moving forward only ("collected by the carrier" is shipping).
    for row in conn.execute("SELECT * FROM parcels WHERE done = 0 AND subject IS NOT NULL").fetchall():
        fields = parse.extract("", row["subject"], "")
        old_rank = STATUS_RANK.get(row["status"], 0)
        if fields["status"] and STATUS_RANK.get(fields["status"], 0) > old_rank:
            conn.execute("UPDATE parcels SET status = ? WHERE id = ?", (fields["status"], row["id"]))
            notes.append(f"#{row['id']}: status {row['status']} -> {fields['status']} (from its subject).")
    conn.commit()
    # 4. Rows that were given a status of "collected" but never collected.
    cur = conn.execute("UPDATE parcels SET status = 'shipped' WHERE status = 'collected' AND done = 0")
    if cur.rowcount:
        notes.append(f"{cur.rowcount} row(s) marked collected without a pickup; set to shipped.")
    conn.commit()
    # 3. Several rows with the same tracking number: merge into the oldest.
    dupes = conn.execute("SELECT tracking FROM parcels WHERE tracking IS NOT NULL "
                         "GROUP BY tracking HAVING COUNT(*) > 1").fetchall()
    for d in dupes:
        ids = [r["id"] for r in conn.execute("SELECT id FROM parcels WHERE tracking = ? ORDER BY id",
                                             (d["tracking"],))]
        for other in ids[1:]:
            merge_parcels(conn, ids[0], other)
            notes.append(f"Merged #{other} into #{ids[0]} (same tracking number {d['tracking']}).")
    return notes


def set_event_status(conn, event_id, status):
    conn.execute("UPDATE parcel_events SET status = ? WHERE id = ?", (status, event_id))
    conn.commit()


def list_events(conn, parcel_id):
    return conn.execute(
        "SELECT * FROM parcel_events WHERE parcel_id = ? ORDER BY COALESCE(email_date, ''), id",
        (parcel_id,)).fetchall()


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
