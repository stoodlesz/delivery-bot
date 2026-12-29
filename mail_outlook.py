"""Outlook / Hotmail source via Microsoft Graph. Reads delivery mail and archives it.

Setup (one time):
  1. Register an app in Azure (see the steps given to the user), copy its Application (client) ID.
  2. Put it in ~/delivery-bot/.env as:  OUTLOOK_CLIENT_ID=<the id>
  3. Run: python3 mail_outlook.py   and follow the printed device-login step.

Scope is Mail.ReadWrite (read mail, and move/categorise on collection).
"""
import json
import os
from pathlib import Path

import msal
import requests

from parse import START_DATE

BASE = Path(__file__).parent
TOKEN_CACHE = BASE / "outlook_token.json"
SCOPES = ["Mail.ReadWrite"]
GRAPH = "https://graph.microsoft.com/v1.0"
# "consumers" = personal Microsoft accounts (Hotmail/Outlook.com).
AUTHORITY = "https://login.microsoftonline.com/consumers"


def _env_client_id():
    env_file = BASE / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            if line.startswith("OUTLOOK_CLIENT_ID="):
                return line.split("=", 1)[1].strip()
    cid = os.environ.get("OUTLOOK_CLIENT_ID")
    if not cid:
        raise RuntimeError("OUTLOOK_CLIENT_ID missing from .env")
    return cid


def _app():
    cache = msal.SerializableTokenCache()
    if TOKEN_CACHE.exists():
        cache.deserialize(TOKEN_CACHE.read_text())
    app = msal.PublicClientApplication(_env_client_id(), authority=AUTHORITY, token_cache=cache)
    return app, cache


def _token():
    app, cache = _app()
    accounts = app.get_accounts()
    result = app.acquire_token_silent(SCOPES, account=accounts[0]) if accounts else None
    if not result or "access_token" not in result:
        raise RuntimeError("Outlook not authorised yet: run `python3 mail_outlook.py` once")
    if cache.has_state_changed:
        TOKEN_CACHE.write_text(cache.serialize())
        os.chmod(TOKEN_CACHE, 0o600)
    return result["access_token"]


def store_seen(conn, msg_id):
    return conn is not None and conn.execute(
        "SELECT 1 FROM seen_messages WHERE msg_id = ?", (msg_id,)).fetchone() is not None


class OutlookSource:
    def __init__(self):
        self.token = _token()
        self.headers = {"Authorization": f"Bearer {self.token}"}

    def _get(self, url, params=None):
        r = requests.get(url, headers=self.headers, params=params, timeout=30)
        r.raise_for_status()
        return r.json()

    def _to_dict(self, m):
        headers = {h["name"].lower(): h["value"] for h in m.get("internetMessageHeaders", [])}
        # Mailing-list posts are never parcels; skip them.
        if "list-id" in headers or "list-unsubscribe" in headers:
            return {"msg_id": f"outlook:{m['id']}", "gmail_id": None, "sender": "", "subject": "",
                    "date": "", "text": "", "html": None, "skip": True}
        addr = m.get("from", {}).get("emailAddress", {})
        sender = f"{addr.get('name', '')} <{addr.get('address', '')}>"
        body = m.get("body", {})
        is_html = body.get("contentType", "").lower() == "html"
        return {
            "msg_id": f"outlook:{m['id']}",
            # Stored in the same column as Gmail ids; the "outlook:" prefix routes archiving.
            "gmail_id": f"outlook:{m['id']}",
            "sender": sender,
            "subject": m.get("subject", ""),
            "date": m.get("receivedDateTime", ""),
            "text": None if is_html else body.get("content"),
            "html": body.get("content") if is_html else None,
        }

    def get_message(self, message_id):
        """One message, in the same shape fetch_new yields."""
        params = {"$select": "id,subject,from,receivedDateTime,body,internetMessageHeaders"}
        return self._to_dict(self._get(f"{GRAPH}/me/messages/{message_id}", params))

    def fetch_new(self, conn):
        since = f"{START_DATE}T00:00:00Z"
        params = {
            "$top": 50,
            "$orderby": "receivedDateTime desc",
            "$filter": f"receivedDateTime ge {since}",
            "$select": "id,subject,from,receivedDateTime,body,internetMessageHeaders",
        }
        for m in self._get(f"{GRAPH}/me/messages", params).get("value", []):
            if store_seen(conn, f"outlook:{m['id']}"):
                continue
            yield self._to_dict(m)

    def archive(self, message_ids, category):
        """Tag each message with a category and move it to Archive."""
        h = {**self.headers, "Content-Type": "application/json"}
        for mid in message_ids:
            r = requests.patch(f"{GRAPH}/me/messages/{mid}", headers=h,
                               json={"categories": [category]}, timeout=30)
            r.raise_for_status()
            r = requests.post(f"{GRAPH}/me/messages/{mid}/move", headers=h,
                              json={"destinationId": "archive"}, timeout=30)
            r.raise_for_status()
        return len(message_ids)


if __name__ == "__main__":
    app, cache = _app()
    flow = app.initiate_device_flow(scopes=SCOPES)
    if "user_code" not in flow:
        raise SystemExit(f"Could not start sign-in: {flow}")
    print(flow["message"])
    result = app.acquire_token_by_device_flow(flow)
    if "access_token" not in result:
        raise SystemExit(f"Sign-in failed: {result.get('error_description')}")
    TOKEN_CACHE.write_text(cache.serialize())
    os.chmod(TOKEN_CACHE, 0o600)
    print("Outlook authorised; token saved.")
