"""Hermes parcel tracking, read from the data behind myhermes.de's tracking page.

No key and no account. This is Hermes's website endpoint, not a supported API, so it can change
or be blocked without notice. If it stops working, check_tracking logs an error and the bot keeps
working from emails.
"""
import json
import urllib.parse
import urllib.request

URL = "https://api.my-deliveries.de/tnt/v2/shipments/search/"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "application/json",
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
    "X-Language": "de",
    "Referer": "https://www.myhermes.de/",
}
ATTEMPTS = 3

# Hermes parcelStatus -> this bot's status. Codes not listed here are ignored, so an unfamiliar
# step can't move a parcel backwards or into the wrong state.
STATUS_MAP = {
    "ANNOUNCED": "ordered",
    "EDL_BOOKED_PARCELSHOP": "ordered",
    "TAKEN_OVER_BY_HERMES": "shipped",
    "ARRIVED_IN_DESTINATION_REGION": "shipped",
    "DELIVERY_TOUR_STARTED": "out_for_delivery",
    "PARCELSHOP_READY_FOR_COLLECTION": "ready_for_pickup",
    "DELIVERED": "delivered",
    "PARCELSHOP_COLLECTED": "collected",
}


def check(number):
    """Tracking history for one Hermes parcel number. Returns None if Hermes doesn't know the number.
    Otherwise {"status": bot status or None, "carrier": "Hermes", "events": [...]}, where each event is
    {"time": "YYYY-MM-DD" or None, "description": str, "status": bot status or None}."""
    url = URL + urllib.parse.quote(number)
    last_error = None
    for _ in range(ATTEMPTS):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.loads(r.read())
            break
        except urllib.error.HTTPError as e:
            if e.code == 404:  # Hermes doesn't know this number
                return None
            last_error = e
        except OSError as e:  # timeouts and connection errors
            last_error = e
    else:
        raise last_error
    if not data:
        return None
    parcel = data[0]
    events = []
    latest = None
    for step in parcel.get("parcelProgress") or []:
        code = step.get("parcelStatus")
        status = STATUS_MAP.get(code)
        stamp = step.get("timestamp") or ""
        events.append({
            "time": stamp[:10] or None,
            "description": step.get("historyText") or step.get("headlineText") or code or "",
            "status": status,
        })
    # parcelProgress is newest first; the first step with a known status is the current one.
    for ev in events:
        if ev["status"]:
            latest = ev["status"]
            break
    if not events:
        return None
    return {"status": latest, "carrier": "Hermes", "events": events,
            "location": pickup_address(parcel.get("address"))}


def pickup_address(address):
    """A one-line address for the shop the parcel is held at, or None if Hermes didn't give one."""
    if not address or address.get("addressType") != "PARCELSHOP":
        return None
    parts = [address.get("lastName"), address.get("street"),
             " ".join(p for p in [address.get("zipCode"), address.get("city")] if p)]
    text = ", ".join(p for p in parts if p)
    return text or None
