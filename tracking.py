"""Courier tracking checks through 17TRACK (https://www.17track.net/en/api).

Optional. Needs TRACK17_KEY in .env. Without it, check() returns None and the bot
relies on emails alone.

Tracking numbers are sent to 17TRACK. That's the price of automatic checks.
"""
import json
import os
import urllib.request

API = "https://api.17track.net/track/v2.2"
NOT_REGISTERED = -18019902  # 17TRACK error: number isn't registered yet

# 17TRACK main status -> this bot's status. Anything else (Expired, Exception, ...) is ignored.
MAIN_STATUS = {
    "InfoReceived": "ordered",
    "InTransit": "shipped",
    "OutForDelivery": "out_for_delivery",
    "AvailableForPickup": "ready_for_pickup",
    "Delivered": "delivered",
}


def _key():
    return os.environ.get("TRACK17_KEY", "").strip()


def configured():
    return bool(_key())


def _post(path, body):
    req = urllib.request.Request(
        API + path, data=json.dumps(body).encode(), method="POST",
        headers={"17token": _key(), "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def check(numbers):
    """Latest tracking info for each number. Returns {number: info} for the numbers 17TRACK
    accepted, where info = {"status": bot status or None, "carrier": name or None,
    "events": [{"time": "YYYY-MM-DD", "description": str, "status": bot status or None}]}.
    Returns None if the key isn't set. Raises on network or API errors."""
    if not configured() or not numbers:
        return None
    numbers = list(numbers)[:40]
    body = [{"number": n} for n in numbers]
    res = _post("/gettrackinfo", body)
    if res.get("code") != 0:
        raise RuntimeError(f"17TRACK error {res.get('code')}")
    # Only numbers 17TRACK says aren't registered yet get registered (that's what costs quota).
    rejected = res.get("data", {}).get("rejected", [])
    new = [r["number"] for r in rejected if (r.get("error") or {}).get("code") == NOT_REGISTERED]
    if new:
        _post("/register", [{"number": n} for n in new])
        retry = _post("/gettrackinfo", [{"number": n} for n in new])
        if retry.get("code") == 0:
            res["data"]["accepted"] = res["data"].get("accepted", []) + retry["data"].get("accepted", [])
    out = {}
    for item in res.get("data", {}).get("accepted", []):
        info = item.get("track_info") or {}
        latest = (info.get("latest_status") or {}).get("status")
        providers = (info.get("tracking") or {}).get("providers") or []
        carrier = (providers[0].get("provider") or {}).get("name") if providers else None
        events = []
        for prov in providers:
            for ev in prov.get("events") or []:
                events.append({
                    "time": (ev.get("time_utc") or "")[:10] or None,
                    "description": ev.get("description") or "",
                    "status": MAIN_STATUS.get(ev.get("stage")),
                })
        out[item["number"]] = {"status": MAIN_STATUS.get(latest), "carrier": carrier, "events": events}
    return out
