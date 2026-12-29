"""Gmail source. Reads delivery emails and, on collection, labels and archives them.

Setup (one time):
  pip3 install google-api-python-client google-auth-oauthlib
  1. Google Cloud Console -> create project -> enable Gmail API.
  2. OAuth consent screen (External, add your address as a test user).
  3. Credentials -> OAuth client ID -> Desktop app -> download JSON to
     ~/delivery-bot/gmail_credentials.json
  4. Run: python3 mail_gmail.py   (opens a browser to consent; saves gmail_token.json)

Scope is gmail.modify (read + change labels). Needed for archiving. If you
authorised an earlier version with readonly, delete gmail_token.json and run step 4 again.
"""
import base64
import email
import os
from email import policy
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from parse import CARRIER_DOMAINS, START_DATE

BASE = Path(__file__).parent
SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]
TOKEN_FILE = BASE / "gmail_token.json"
CREDS_FILE = BASE / "gmail_credentials.json"

# Mail that matches any of these is considered: delivery wording, mail from a courier's
# address (even with no keyword), or a forwarded mail (from Outlook) that names a courier.
KEYWORDS = ('deliver OR delivery OR parcel OR package OR collect OR pickup OR tracking '
            'OR "out for delivery" OR "ready to collect" OR shipped OR "on its way" OR "in transit" '
            'OR dispatched OR sendung OR paket OR zustellung OR abholung OR packstation '
            'OR paketshop OR filiale OR zugestellt OR versendet')
SENDER_TERMS = " OR ".join(f"from:{d}" for d in CARRIER_DOMAINS)
FORWARD_TERMS = ('subject:(fw OR fwd) (evri OR dhl OR dpd OR gls OR hermes OR fedex OR ups OR usps '
                 'OR "royal mail" OR postnl OR cainiao)')
# Everything you've filed under your Gmail "Delivery" label is always considered, keyword or not.
QUERY = f"after:{START_DATE.replace('-', '/')} (({KEYWORDS}) OR ({SENDER_TERMS}) OR ({FORWARD_TERMS}) OR label:delivery)"


def _credentials():
    creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES) if TOKEN_FILE.exists() else None
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        TOKEN_FILE.write_text(creds.to_json())
        return creds
    raise RuntimeError("Gmail not authorised yet: run `python3 mail_gmail.py` once")


def _body_parts(msg):
    text = msg.get_body(preferencelist=("plain",))
    html = msg.get_body(preferencelist=("html",))
    return (text.get_content() if text else None), (html.get_content() if html else None)


class GmailSource:
    def __init__(self):
        self.service = build("gmail", "v1", credentials=_credentials(), cache_discovery=False)

    def fetch_new(self, conn):
        """Yield every matching message not yet processed, across all result pages."""
        page = None
        while True:
            args = {"userId": "me", "q": QUERY, "maxResults": 100}
            if page:
                args["pageToken"] = page
            res = self.service.users().messages().list(**args).execute()
            for ref in res.get("messages", []):
                msg_id = f"gmail:{ref['id']}"
                if conn.execute("SELECT 1 FROM seen_messages WHERE msg_id = ?", (msg_id,)).fetchone():
                    continue  # already handled on an earlier poll; don't download it again
                yield self.get_message(ref["id"])
            page = res.get("nextPageToken")
            if not page:
                break

    def get_message(self, gmail_id):
        """One message, in the same shape fetch_new yields."""
        msg_id = f"gmail:{gmail_id}"
        raw = self.service.users().messages().get(userId="me", id=gmail_id, format="raw").execute()
        msg = email.message_from_bytes(base64.urlsafe_b64decode(raw["raw"]), policy=policy.default)
        # Mailing-list posts (e.g. "via Eurograd") are never parcels; skip them.
        if msg.get("List-Id") or msg.get("List-Unsubscribe"):
            return {"msg_id": msg_id, "gmail_id": None, "sender": "", "subject": "",
                    "date": "", "text": "", "html": None, "skip": True}
        text, html = _body_parts(msg)
        return {"msg_id": msg_id, "gmail_id": gmail_id, "sender": msg.get("From", ""),
                "subject": msg.get("Subject", ""), "date": msg.get("Date", ""),
                "text": text, "html": html}

    def _label_id(self, name):
        labels = self.service.users().labels().list(userId="me").execute().get("labels", [])
        for label in labels:
            if label["name"] == name:
                return label["id"]
        created = self.service.users().labels().create(
            userId="me",
            body={"name": name, "labelListVisibility": "labelShow", "messageListVisibility": "show"},
        ).execute()
        return created["id"]

    def archive(self, gmail_ids, label_name):
        """Add a label to each message and remove it from the inbox."""
        if not gmail_ids:
            return 0
        label_id = self._label_id(label_name)
        for mid in gmail_ids:
            self.service.users().messages().modify(
                userId="me", id=mid,
                body={"addLabelIds": [label_id], "removeLabelIds": ["INBOX"]},
            ).execute()
        return len(gmail_ids)


if __name__ == "__main__":
    from google_auth_oauthlib.flow import InstalledAppFlow
    flow = InstalledAppFlow.from_client_secrets_file(str(CREDS_FILE), SCOPES)
    creds = flow.run_local_server(port=0)
    TOKEN_FILE.write_text(creds.to_json())
    os.chmod(TOKEN_FILE, 0o600)
    print("Gmail authorised; token saved.")
