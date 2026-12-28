"""Telegram delivery bot: polls mail sources, tracks parcels, sends pickup reminders.

Setup:
  1. Put TELEGRAM_TOKEN and ALLOWED_CHAT_ID in ~/delivery-bot/.env (chmod 600).
  2. python3 bot.py
Only ALLOWED_CHAT_ID can use the bot.
"""
import json
import os
import threading
import time
import urllib.parse
import urllib.request
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

import parse
import store

BASE_DIR = Path(__file__).parent
REMIND_EVERY = 6 * 3600  # re-remind about a waiting parcel every 6 hours
MAIL_EVERY = 15 * 60     # check mail every 15 minutes
GMAIL = None             # set in main() if Gmail is connected
OUTLOOK = None           # set in main() if Outlook is connected


def load_env():
    env_file = BASE_DIR / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


load_env()
TOKEN = os.environ["TELEGRAM_TOKEN"]
ALLOWED = int(os.environ["ALLOWED_CHAT_ID"])
API = f"https://api.telegram.org/bot{TOKEN}"


def tg(method, **params):
    data = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None}).encode()
    with urllib.request.urlopen(f"{API}/{method}", data=data, timeout=70) as r:
        return json.loads(r.read())["result"]


def send(text, chat_id=ALLOWED, keyboard=None):
    params = {"chat_id": chat_id, "text": text, "disable_web_page_preview": "true"}
    if keyboard:
        params["reply_markup"] = json.dumps({"inline_keyboard": keyboard})
    return tg("sendMessage", **params)


def pretty_date(iso):
    if not iso:
        return None
    return datetime.strptime(iso, "%Y-%m-%d").strftime("%d %b %Y")


def title(p):
    """Shop name first, then the carrier, so the card reads 'Zara · DHL'."""
    parts = [p["retailer"] or "Parcel"]
    if p["carrier"]:
        parts.append(p["carrier"])
    if p["international"]:
        parts.append("🌍 International")
    return " · ".join(parts)


def fmt(p, show_id=False):
    icon = "✅" if p["done"] else "📦"
    head = f"{icon} {title(p)}"
    if show_id:
        head += f"  (#{p['id']})"
    lines = [head]
    if p["subject"]:
        lines.append(f"Email: {p['subject']}")
    if p["ordered_at"]:
        lines.append(f"Ordered: {pretty_date(p['ordered_at'])}")
    lines.append(f"Status: {p['status'] or 'unknown'}")
    if p["collected_at"]:
        lines.append(f"Collected: {pretty_date(p['collected_at'])}")
    if p["location"]:
        lines.append(f"Location: {p['location']}")
    if p["stops_away"] is not None:
        lines.append(f"Doors away: {p['stops_away']}")
    if p["tracking"]:
        lines.append(f"Tracking: {p['tracking']}")
    if p["pickup_code"]:
        lines.append(f"Pickup code: {p['pickup_code']}")
    for label, key in (("Pickup link", "pickup_url"), ("QR", "qr_url"), ("Track", "track_url")):
        if p[key]:
            lines.append(f"{label}: {p[key]}")
    return "\n".join(lines)


def parcel_keyboard(p):
    """Buttons under each parcel: collect it, and open any links it has."""
    if p["done"]:
        return None
    rows = [[{"text": "✅ Collected", "callback_data": f"done:{p['id']}"}]]
    links = []
    for label, key in (("🔗 Pickup", "pickup_url"), ("📱 QR", "qr_url"), ("🚚 Track", "track_url")):
        if p[key]:
            links.append({"text": label, "url": p[key]})
    if links:
        rows.append(links)
    return rows


def send_parcel(p, chat_id=ALLOWED):
    send(fmt(p), chat_id=chat_id, keyboard=parcel_keyboard(p))


def collect(conn, p):
    """Mark a parcel collected and archive its emails with a dated label.

    Returns a short status string for the chat."""
    today = date.today().isoformat()
    store.mark_done(conn, p["id"], today)
    refs = [i for i in (p["gmail_ids"] or "").split(",") if i]
    label = f"collected ({today}) please see bot"
    if not refs:
        return f"Marked {title(p)} as collected. No emails to archive."
    outlook_ids = [r[len("outlook:"):] for r in refs if r.startswith("outlook:")]
    gmail_ids = [r for r in refs if not r.startswith("outlook:")]
    notes, archived = [], 0
    if gmail_ids:
        if GMAIL is None:
            notes.append("Gmail isn't connected, so its emails weren't archived")
        else:
            archived += GMAIL.archive(gmail_ids, label)
    if outlook_ids:
        if OUTLOOK is None:
            notes.append("Outlook isn't connected, so its emails weren't archived")
        else:
            archived += OUTLOOK.archive(outlook_ids, label)
    msg = f"Marked {title(p)} as collected. Archived {archived} email(s) under “{label}”."
    return msg + ("\n" + "; ".join(notes) + "." if notes else "")


def handle_command(text):
    """Return a reply string, or None when the reply was already sent (e.g. parcel cards)."""
    parts = text.strip().split()
    cmd = parts[0].lower().split("@")[0] if parts else ""
    arg = parts[1] if len(parts) > 1 else None
    conn = store.connect()

    if cmd in ("/start", "/help"):
        return ("Commands:\n"
                "/list – open parcels, with buttons\n"
                "/all – include collected parcels\n"
                "/ids – open parcels with their numbers\n"
                "/show <id> – details of one parcel\n"
                "/done – pick a parcel to mark collected (buttons)\n"
                "/done <id> – mark one parcel collected")
    if cmd in ("/list", "/all"):
        rows = store.list_parcels(conn, include_done=(cmd == "/all"))
        if not rows:
            return "No parcels tracked."
        for r in rows:
            send_parcel(r)
        return None
    if cmd == "/ids":
        rows = store.list_parcels(conn)
        if not rows:
            return "No open parcels."
        lines = [f"#{r['id']}  {title(r)}  ({pretty_date(r['ordered_at']) or 'date unknown'})" for r in rows]
        return "\n".join(lines)
    if cmd == "/show" and arg and arg.isdigit():
        p = store.get_parcel(conn, int(arg))
        if not p:
            return "No parcel with that number."
        send_parcel(p)
        return None
    if cmd == "/done":
        if arg and arg.isdigit():
            p = store.get_parcel(conn, int(arg))
            if not p:
                return "No parcel with that number."
            return collect(conn, p)
        rows = store.list_parcels(conn)
        if not rows:
            return "Nothing open to mark as collected."
        for r in rows:
            send_parcel(r)
        return None
    return "Unknown command. Send /help."


def handle_callback(cb):
    """Button presses from parcel cards."""
    data = cb.get("data", "")
    tg("answerCallbackQuery", callback_query_id=cb["id"])
    if not data.startswith("done:"):
        return
    conn = store.connect()
    parcel_id = int(data.split(":", 1)[1])
    p = store.get_parcel(conn, parcel_id)
    if not p:
        send("That parcel is no longer tracked.")
        return
    result = collect(conn, p)
    p = store.get_parcel(conn, parcel_id)
    msg = cb.get("message") or {}
    tg("editMessageText", chat_id=msg["chat"]["id"], message_id=msg["message_id"],
       text=fmt(p), disable_web_page_preview="true")
    send(result)


def poll_telegram():
    offset = None
    while True:
        try:
            updates = tg("getUpdates", timeout=50, offset=offset)
        except Exception as e:  # network blips shouldn't kill the bot
            print("telegram poll error:", e)
            time.sleep(5)
            continue
        for u in updates:
            offset = u["update_id"] + 1
            try:
                if "callback_query" in u:
                    cb = u["callback_query"]
                    if cb.get("from", {}).get("id") == ALLOWED:
                        handle_callback(cb)
                    continue
                msg = u.get("message") or {}
                if msg.get("chat", {}).get("id") != ALLOWED:
                    continue  # ignore everyone else
                reply = handle_command(msg.get("text", ""))
                if reply:
                    send(reply)
            except Exception as e:
                print("update error:", e)


def reminder_loop():
    while True:
        try:
            conn = store.connect()
            for p in store.pickups_due(conn, REMIND_EVERY):
                send("⏰ Waiting for pickup:\n\n" + fmt(p))
                store.mark_reminded(conn, p["id"])
        except Exception as e:
            print("reminder error:", e)
        time.sleep(600)


def ordered_date(date_header):
    """Accepts RFC 2822 (Gmail) or ISO 8601 (Outlook) dates."""
    try:
        return parsedate_to_datetime(date_header).date().isoformat()
    except Exception:
        pass
    try:
        return datetime.fromisoformat(date_header.replace("Z", "+00:00")).date().isoformat()
    except Exception:
        return date.today().isoformat()


def ingest_loop(sources):
    """sources: objects with .fetch_new(conn) yielding dicts with msg_id, gmail_id,
    sender, subject, date, text, html."""
    while True:
        conn = store.connect()
        for src in sources:
            try:
                for m in src.fetch_new(conn):
                    if store.is_seen(conn, m["msg_id"]):
                        continue
                    fields = parse.extract(m["sender"], m["subject"], m["text"], m.get("html"))
                    if fields["tracking"] or fields["pickup_code"] or fields["status"]:
                        key = fields["tracking"] or m["msg_id"]
                        existing = conn.execute("SELECT 1 FROM parcels WHERE key = ?", (key,)).fetchone()
                        if existing is None:
                            fields["ordered_at"] = ordered_date(m.get("date", ""))
                            fields["subject"] = m.get("subject") or None
                        if m.get("gmail_id"):
                            fields["gmail_ids"] = m["gmail_id"]
                        p = store.upsert_parcel(conn, key, **fields)
                        if p["done"]:
                            pass  # already collected; keep it archived, don't re-alert
                        elif fields["status"] == "ready_for_pickup" and p["last_reminded"] == 0:
                            send("📬 New pickup ready:\n\n" + fmt(p), keyboard=parcel_keyboard(p))
                            store.mark_reminded(conn, p["id"])
                    store.mark_seen(conn, m["msg_id"])
            except Exception as e:
                print(f"mail source {type(src).__name__} error:", e)
        time.sleep(MAIL_EVERY)


def main():
    global GMAIL, OUTLOOK
    sources = []
    try:
        from mail_gmail import GmailSource
        GMAIL = GmailSource()
        sources.append(GMAIL)
    except Exception as e:
        print("Gmail source not active:", e)
    try:
        from mail_outlook import OutlookSource
        OUTLOOK = OutlookSource()
        sources.append(OUTLOOK)
    except Exception as e:
        print("Outlook source not active:", e)

    threading.Thread(target=reminder_loop, daemon=True).start()
    threading.Thread(target=ingest_loop, args=(sources,), daemon=True).start()
    print("bot running")
    poll_telegram()


if __name__ == "__main__":
    main()
