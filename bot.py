"""Telegram delivery bot: polls mail sources, tracks parcels, sends updates and pickup reminders.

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

import parse
import store
import dhl_tracking
import hermes_tracking
import tracking
from config import DATA_DIR

REMIND_EVERY = 6 * 3600  # re-remind about a waiting parcel every 6 hours
MAIL_EVERY = 15 * 60        # check mail every 15 minutes
TRACK_EVERY = 6 * 3600   # check courier tracking every 6 hours
TRACKING_PREFIXES = ("track17:", "dhl:", "hermes:")  # timeline entries that came from tracking, not email
GMAIL = None             # set in main() if Gmail is connected
OUTLOOK = None           # set in main() if Outlook is connected
SOURCES = []             # mail sources, set in main()
MAIL_LOCK = threading.Lock()  # one mail check at a time (background loop or /list)

STATUS_LABEL = {
    "ordered": "Ordered",
    "shipped": "Shipped",
    "out_for_delivery": "Out for delivery",
    "ready_for_pickup": "Ready for pickup",
    "delivered": "Delivered",
    "collected": "Collected",
}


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
    if p["order_no"]:
        lines.append(f"Order: {p['order_no']}")
    if p["ordered_at"]:
        lines.append(f"Ordered: {pretty_date(p['ordered_at'])}")
    lines.append(f"Status: {STATUS_LABEL.get(p['status'], p['status'] or 'unknown')}")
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
    # Links are not printed here; the buttons under the card open them.
    return "\n".join(lines)


def timeline(conn, p):
    """One line per update about this parcel (emails and tracking), oldest first. None if there are none."""
    events = store.list_events(conn, p["id"])
    if not events:
        return None
    lines = ["Updates:"]
    for e in events:
        source = "Tracking" if (e["msg_id"] or "").startswith(TRACKING_PREFIXES) else "Email"
        what = STATUS_LABEL.get(e["status"], source) if e["status"] else source
        lines.append(f"• {pretty_date(e['email_date']) or '?'} – {what}: {e['subject'] or '(no subject)'}")
    return "\n".join(lines)


def parcel_keyboard(p):
    """Buttons under each parcel: collect it, check for updates, see the update history, open links."""
    if p["done"]:
        return None
    rows = [[{"text": "✅ Collected", "callback_data": f"done:{p['id']}"}],
            [{"text": "🔄 Check updates", "callback_data": f"check:{p['id']}"},
             {"text": "📜 Updates", "callback_data": f"hist:{p['id']}"}]]
    if p["status"] != "delivered":
        rows[1].append({"text": "📬 Delivered", "callback_data": f"deliv:{p['id']}"})
    links = []
    if p["location"] and p["status"] == "ready_for_pickup":
        # Opens the pickup point in Google Maps, searched by its address.
        links.append({"text": "🗺️ Map", "url": "https://www.google.com/maps/search/?api=1&query=" +
                      urllib.parse.quote(p["location"])})
    # Track falls back to the courier's own tracking page when the emails had no link.
    track = p["track_url"] or parse.default_track_link(p["carrier"], p["tracking"])
    for label, url in (("🔗 Pickup", p["pickup_url"]), ("📱 QR", p["qr_url"]), ("🚚 Track", track)):
        if url:
            links.append({"text": label, "url": url})
    if links:
        rows.append(links)
    return rows


def send_parcel(p, chat_id=ALLOWED):
    # Cards always show the parcel number, so it can be typed into /show, /merge and /done.
    # Parcels waiting at a pickup point get a banner, so they stand out in /list.
    banner = "🚨🚨 READY TO COLLECT 🚨🚨\n" if p["status"] == "ready_for_pickup" and not p["done"] else ""
    send(banner + fmt(p, show_id=True), chat_id=chat_id, keyboard=parcel_keyboard(p))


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
                "/list – open parcels, with buttons (checks mail and tracking first)\n"
                "/all – include collected parcels (checks first)\n"
                "/ids – open parcels with their numbers\n"
                "/show <number> – one parcel with its updates (number, tracking or order no.)\n"
                "/show – list open parcels with their numbers\n"
                "/track <number> <tracking no.> [link] – set a parcel's tracking number and/or link\n"
                "/merge <keep> <other> – join two parcels that are the same purchase\n"
                "/done – pick a parcel to mark collected (buttons)\n"
                "/done <id> – mark one parcel collected")
    if cmd in ("/list", "/all"):
        send("🔎 Checking mail and tracking for updates…")
        refresh_all(conn)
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
    if cmd == "/track":
        # /track <number> [tracking number] [link]: a link starts with http, anything else is a tracking number.
        if len(parts) < 3 or not parts[1].isdigit():
            return ("Usage: /track <number> <tracking number> [link]\n"
                    "Example: /track 4 AB123456789GB https://example.com/track/AB123456789GB")
        p = store.get_parcel(conn, int(parts[1]))
        if not p:
            return "No parcel with that number."
        new_tracking, new_link = None, None
        for token in parts[2:]:
            if token.startswith(("http://", "https://")):
                new_link = token
            else:
                new_tracking = token.upper()
        if new_tracking:
            clash = conn.execute("SELECT id FROM parcels WHERE tracking = ? AND id != ?",
                                 (new_tracking, p["id"])).fetchone()
            if clash:
                return (f"Tracking number {new_tracking} already belongs to parcel #{clash['id']}. "
                        f"If they're the same parcel, use /merge {clash['id']} {p['id']}.")
        if not (new_tracking or new_link):
            return "Nothing to update: give a tracking number, a link, or both."
        store.save(conn, p["key"], {"tracking": new_tracking, "track_url": new_link}, row=p)
        if new_tracking and p["tracking"] and p["tracking"] != new_tracking:
            store.add_alias(conn, p["id"], p["tracking"])  # keep the old number as an alias
        updated = store.get_parcel(conn, p["id"])
        send_parcel(updated)
        return None
    if cmd == "/merge":
        ids = parts[1:3]
        if len(ids) != 2 or not all(i.isdigit() for i in ids) or ids[0] == ids[1]:
            return "Usage: /merge <keep number> <other number>  (the other one is folded into the first)"
        keep, other = (store.get_parcel(conn, int(i)) for i in ids)
        if not keep or not other:
            return "One of those parcel numbers doesn't exist."
        store.merge_parcels(conn, keep["id"], other["id"])
        return f"Merged #{other['id']} into #{keep['id']}. Use /show {keep['id']} to see it."
    if cmd == "/show":
        if not arg:
            rows = store.list_parcels(conn)
            if not rows:
                return "No open parcels. Use /show <number> for a parcel you've marked collected."
            lines = [f"#{r['id']}  {title(r)}" for r in rows]
            return "Usage: /show <number>\nOpen parcels:\n" + "\n".join(lines)
        # Accept the parcel number, or a tracking or order number.
        p = store.get_parcel(conn, int(arg)) if arg.isdigit() else None
        if p is None:
            p = conn.execute("SELECT * FROM parcels WHERE tracking = ? OR order_no = ? OR aliases LIKE ? "
                             "ORDER BY done, id LIMIT 1", (arg, arg, f"%,{arg},%")).fetchone()
        if p is None:
            return f"No parcel found for {arg}."
        send_parcel(p)
        return timeline(conn, p) or "No updates recorded yet."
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
    if ":" not in data:
        return
    action, _, raw_id = data.partition(":")
    if not raw_id.isdigit():
        return
    conn = store.connect()
    parcel_id = int(raw_id)
    p = store.get_parcel(conn, parcel_id)
    if not p:
        send("That parcel is no longer tracked.")
        return
    if action == "check":
        send(f"🔎 Checking for updates on {title(p)}…")
        if SOURCES:
            ingest_once(SOURCES)
        check_tracking(conn, [p])
        rescan_parcel(conn, p)
        p = store.get_parcel(conn, parcel_id)
        send(f"Latest status: {STATUS_LABEL.get(p['status'], p['status'])}")
        send_parcel(p)
        return
    if action == "deliv":
        # Recorded as a timeline entry, so later email or tracking checks can't undo it.
        store.add_event(conn, parcel_id, f"manual:{parcel_id}", date.today().isoformat(),
                        "Marked delivered by you", "delivered", p["tracking"])
        new = store.save(conn, p["key"], {"status": store.advance_status(p["status"], "delivered")}, row=p)
        send(f"📬 {title(new)} marked delivered.")
        send_parcel(new)
        return
    if action == "hist":
        send(timeline(conn, p) or f"No updates recorded yet for {title(p)}.")
        return
    if action != "done":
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


def announce(conn, was, p):
    """Send Telegram messages for anything new about a parcel. `was` is the row before this email."""
    if p["done"]:
        return
    old_status = was["status"] if was else None
    if p["status"] == "ready_for_pickup" and p["last_reminded"] == 0:
        send("🚨🚨 READY TO COLLECT 🚨🚨\n📬 Your parcel is waiting for you\n\n" + fmt(p),
             keyboard=parcel_keyboard(p))
        store.mark_reminded(conn, p["id"])
    elif was is None:
        if p["status"] not in (None, "ordered"):
            send("🆕🆕 NEW PARCEL 🆕🆕\n\n" + fmt(p), keyboard=parcel_keyboard(p))
    elif p["status"] != old_status:
        send(f"🔔🔔 LATEST UPDATE 🔔🔔\n🔄 Now: {STATUS_LABEL.get(p['status'], p['status'])}\n\n" + fmt(p),
             keyboard=parcel_keyboard(p))
    elif was["tracking"] is None and p["tracking"]:
        send("🔢🔢 TRACKING NUMBER ADDED 🔢🔢\n\n" + fmt(p), keyboard=parcel_keyboard(p))


def process_email(conn, m):
    """Attach one email to the parcel it belongs to, creating the parcel if it's new."""
    if m.get("skip"):
        return
    if ordered_date(m.get("date", "")) < parse.START_DATE:
        return  # older than the start date: not relevant
    fields = parse.extract(m["sender"], m["subject"], m["text"], m.get("html"))
    links = fields.pop("link_numbers", [])  # other tracking numbers in this email's links
    if not (fields["tracking"] or fields["pickup_code"] or fields["status"]):
        return
    email_date = ordered_date(m.get("date", ""))
    gmail_ids = m.get("gmail_id") or None

    row, ambiguous = store.find_match(conn, fields["retailer"], fields["carrier"],
                                      fields["tracking"], fields["order_no"], email_date,
                                      fields["pickup_code"], numbers=links)
    if row is None:
        if fields["tracking"]:
            key = fields["tracking"]
        elif fields["order_no"] and fields["retailer"]:
            key = f"order:{fields['retailer'].lower()}:{fields['order_no']}"
        else:
            key = m["msg_id"]
        p = store.save(conn, key, {**fields, "ordered_at": email_date,
                                   "subject": m.get("subject") or None, "gmail_ids": gmail_ids})
        for n in [fields["tracking"], *links]:
            store.add_alias(conn, p["id"], n)
        if ambiguous:
            options = ", ".join(f"#{c['id']} ({title(c)})" for c in ambiguous)
            send(f"⚠️ Not sure which open parcel this email belongs to: {options}.\n"
                 f"I made it a new parcel #{p['id']}. If it's one of those, send "
                 f"/merge <that number> {p['id']}.")
    else:
        upd = {**fields, "status": store.advance_status(row["status"], fields["status"]),
               "gmail_ids": gmail_ids}
        if row["tracking"] and fields["tracking"] and fields["tracking"] != row["tracking"]:
            upd["tracking"] = None  # keep the parcel's own number; the other one becomes an alias
        p = store.save(conn, row["key"], upd, row=row)
        for n in [fields["tracking"], *links]:
            store.add_alias(conn, p["id"], n)

    store.add_event(conn, p["id"], m["msg_id"], email_date, m.get("subject"),
                    fields["status"], fields["tracking"])
    announce(conn, row, p)


def ingest_once(sources):
    """Check every mail source once and process anything new. Safe to call from two threads."""
    with MAIL_LOCK:
        conn = store.connect()
        for src in sources:
            try:
                for m in src.fetch_new(conn):
                    if store.is_seen(conn, m["msg_id"]):
                        continue
                    try:
                        process_email(conn, m)
                    except Exception as e:
                        print(f"could not process {m['msg_id']}:", e)  # don't retry a broken email forever
                    store.mark_seen(conn, m["msg_id"])
            except Exception as e:
                print(f"mail source {type(src).__name__} error:", e)


def ingest_loop(sources):
    while True:
        ingest_once(sources)
        time.sleep(MAIL_EVERY)


def apply_tracking(conn, p, info, prefix):
    """Record one courier's answer for parcel p: its events, its status, and any alerts."""
    was = store.get_parcel(conn, p["id"])
    for ev in info["events"]:
        store.add_event(conn, was["id"], f"{prefix}:{p['tracking']}:{ev['time']}", ev["time"],
                        ev["description"], ev["status"], p["tracking"])
    fields = {"carrier": info["carrier"],
              "status": store.advance_status(was["status"], info["status"])}
    if info.get("location"):
        fields["location"] = info["location"]  # the shop the courier says the parcel is held at
    new = store.save(conn, was["key"], fields, row=was)
    announce(conn, was, new)


def check_tracking(conn, parcels):
    """Ask the courier for each open parcel with a tracking number and record anything new.
    DHL parcels use DHL's public page. Other couriers use 17TRACK, if TRACK17_KEY is set."""
    open_ = [p for p in parcels if p["tracking"] and not p["done"]]
    for p in open_:
        if p["carrier"] != "DHL":
            continue
        try:
            info = dhl_tracking.check(p["tracking"])
        except Exception as e:
            print("DHL check error:", p["tracking"], e)
            continue
        if info:
            apply_tracking(conn, p, info, "dhl")
    for p in open_:
        number = next((n for n in [p["tracking"], *store._alias_list(p["aliases"])] if n.startswith("H")), None)
        if not number:
            continue
        try:
            info = hermes_tracking.check(number)
        except Exception as e:
            print("Hermes check error:", number, e)
            continue
        if info:
            apply_tracking(conn, p, info, "hermes")
    others = [p for p in open_ if p["carrier"] != "DHL"]
    if not others or not tracking.configured():
        return
    by_number = {p["tracking"]: p for p in others}
    try:
        results = tracking.check(list(by_number)) or {}
    except Exception as e:
        print("17TRACK check error:", e)
        return
    for number, info in results.items():
        if number in by_number:
            apply_tracking(conn, by_number[number], info, "track17")


def rescan_parcel(conn, p):
    """Re-read this parcel's emails (its archive list, which also covers parcels from before the
    timeline existed) with the current parser, so status words update: 'collected by the carrier'
    is shipping, not a pickup. The parcel's status becomes the most advanced status any of its emails
    or tracking events report. Returns True if the status changed."""
    was = store.get_parcel(conn, p["id"])
    if was["done"]:
        return False
    fresh = {}  # message key ("gmail:<id>" / "outlook:<id>") -> status its current text implies
    for ref in (i for i in (was["gmail_ids"] or "").split(",") if i):
        if ref.startswith("outlook:"):
            reader, mid, key = OUTLOOK, ref[len("outlook:"):], ref
        else:
            reader, mid, key = GMAIL, ref, f"gmail:{ref}"
        if reader is None:
            continue
        try:
            m = reader.get_message(mid)
        except Exception as e:
            print("rescan could not read", key, e)
            continue
        if not m.get("skip"):
            fresh[key] = parse.extract(m["sender"], m["subject"], m["text"], m.get("html"))["status"]
    statuses = []
    for ev in store.list_events(conn, was["id"]):
        msg = ev["msg_id"] or ""
        if msg in fresh and fresh[msg] != ev["status"]:
            store.set_event_status(conn, ev["id"], fresh[msg])
            statuses.append(fresh[msg])
        else:
            statuses.append(ev["status"])  # unchanged email, or a tracking event
    statuses += [s_ for key, s_ in fresh.items() if s_]
    best = None
    for status in statuses:
        if status:
            best = store.advance_status(best, status)
    if best is None or best == was["status"]:
        return False
    new = store.save(conn, was["key"], {"status": best}, row=was)
    announce(conn, was, new)
    return True


def refresh_all(conn):
    """Check every mail source, the courier tracking, and re-read the emails of open parcels."""
    if SOURCES:
        ingest_once(SOURCES)
    check_tracking(conn, store.list_parcels(conn))
    for p in store.list_parcels(conn):
        rescan_parcel(conn, p)


def tracking_loop():
    while True:
        try:
            conn = store.connect()
            check_tracking(conn, store.list_parcels(conn))
        except Exception as e:
            print("tracking loop error:", e)
        time.sleep(TRACK_EVERY)


def main():
    global GMAIL, OUTLOOK, SOURCES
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
    SOURCES = sources

    threading.Thread(target=reminder_loop, daemon=True).start()
    threading.Thread(target=ingest_loop, args=(sources,), daemon=True).start()
    threading.Thread(target=tracking_loop, daemon=True).start()
    print("courier tracking: DHL on" + ("; 17TRACK on" if tracking.configured() else
          "; 17TRACK off (set TRACK17_KEY in .env to turn on)"))
    print("bot running")
    poll_telegram()


if __name__ == "__main__":
    main()
