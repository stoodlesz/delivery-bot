"""DHL parcel tracking, read from the data behind dhl.de's public tracking page.

No key and no account. This is DHL's website endpoint, not a supported API, so it can
change or be blocked without notice. If it stops working, check_tracking logs an error
and the bot keeps working from emails.
"""
import json
import urllib.parse
import urllib.request

import parse

URL = "https://www.dhl.de/int-verfolgen/data/search?"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-GB,en;q=0.9",
    "Referer": "https://www.dhl.de/int-verfolgen/",
}
ATTEMPTS = 3  # the endpoint sometimes drops a connection; retry before giving up


def check(number):
    """Tracking history for one DHL parcel number. Returns None if DHL doesn't know the number.
    Otherwise {"status": bot status or None, "carrier": "DHL", "events": [...]}, where each
    event is {"time": "YYYY-MM-DD" or None, "description": str, "status": bot status or None}."""
    query = urllib.parse.urlencode({"piececode": number, "language": "en"})
    last_error = None
    for _ in range(ATTEMPTS):
        try:
            req = urllib.request.Request(URL + query, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.loads(r.read())
            break
        except OSError as e:  # timeouts and connection errors (urllib's are OSError subclasses)
            last_error = e
    else:
        raise last_error
    shipments = data.get("sendungen") or []
    if not shipments:
        return None
    details = shipments[0].get("sendungsdetails") or {}
    history = details.get("sendungsverlauf") or {}
    events = []
    for ev in history.get("events") or []:
        text = ev.get("status") or ""
        events.append({
            "time": (ev.get("datum") or "")[:10] or None,
            "description": text,
            "status": parse.status_from_text(text),
        })
    if not events and not history.get("status"):
        return None
    if details.get("istZugestellt"):
        status = "delivered"
    else:
        status = parse.status_from_text(history.get("status"))
    return {"status": status, "carrier": "DHL", "events": events}
