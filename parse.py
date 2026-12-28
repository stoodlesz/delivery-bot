"""Heuristic extraction of delivery details from an email.

Carrier and retailer emails vary a lot, so this is deliberately simple and
returns only what it can find. Unknown fields are None, and upsert_parcel
never overwrites a stored value with None.
"""
import html
import re
from email.utils import parseaddr

CARRIERS = {
    "ups.com": "UPS",
    "fedex.com": "FedEx",
    "dpd.co.uk": "DPD",
    "dpd.com": "DPD",
    "dpd.de": "DPD",
    "royalmail.com": "Royal Mail",
    "evri.com": "Evri",
    "hermes": "Evri",
    "dhl.com": "DHL",
    "dhl.de": "DHL",
    "gls-": "GLS",
    "gls-group": "GLS",
    "yodel": "Yodel",
    "parcelforce": "Parcelforce",
    "usps.com": "USPS",
}

# Carriers that usually mean a parcel crossing a border.
INTERNATIONAL_CARRIERS = {"DHL", "FedEx", "UPS", "USPS"}
INTERNATIONAL_RE = re.compile(
    r"\b(international|customs|import (duty|duties|vat)|duties and taxes|outside the uk|from abroad)\b",
    re.I,
)

# English and German phrasing. Checked in order; first match wins.
STATUS_PATTERNS = [
    ("collected", r"\b(collected|picked up|abgeholt)\b"),
    ("ready_for_pickup", r"\b(ready for (pick ?up|collection)|available for (pick ?up|collection)|waiting for (you|collection)|"
                         r"zur abholung bereit|abholbereit|bereit zur abholung|zur abholung|packstation|paketshop|filiale|abholstation)\b"),
    # "expected to arrive ... delivered by" is an in-transit notice, not a delivery.
    ("shipped", r"\b(handed (over|to)|in preparation|expected to arrive|verladen|in vorbereitung)\b"),
    # "delivered to a ParcelShop" / "have your parcel delivered" are adverts, not deliveries.
    ("delivered", r"\b(has been delivered|was delivered|wurde zugestellt|zugestellt)\b|(?<!your parcel )\bdelivered\b(?! (to|by)\b)"),
    # "let you know when it's out for delivery" is a future notice, not the event.
    ("out_for_delivery", r"\b((?<!know when it's )(?<!know when it is )out for delivery|in zustellung|kommt heute)\b"),
    ("shipped", r"\b(shipped|dispatched|on its way|in transit|versendet|unterwegs|auf dem weg|versand)\b"),
    ("ordered", r"\b(order confirmed|thank you for your order|order placed|vielen dank für ihre bestellung|bestellbestätigung)\b"),
]

TRACKING_RE = re.compile(r"\b(1Z[0-9A-Z]{16}|[A-Z]{2}\d{9}GB|\d{10,22})\b")
PICKUP_CODE_RE = re.compile(
    r"(?:pick ?up|collection|access|verification|security|delivery)\s+code\s*[:\-]?\s*([A-Z0-9][A-Z0-9\-]{3,11})"
    r"|(?:abholcode|abholnummer|code zur abholung)\s*[:\-]?\s*([A-Z0-9][A-Z0-9\-]{3,11})",
    re.I,
)
URL_RE = re.compile(r"https?://[^\s\"'<>)]+")


def html_to_text(raw):
    raw = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</p>|</tr>|</div>", "\n", raw)
    text = re.sub(r"<[^>]+>", " ", raw)
    return re.sub(r"[ \t]+", " ", html.unescape(text))


# Countries you don't count as "international". Parcels from these are domestic.
DOMESTIC_COUNTRIES = {"DE"}

TLD_COUNTRY = {
    "de": "DE", "fr": "FR", "it": "IT", "es": "ES", "nl": "NL", "be": "BE", "at": "AT",
    "pl": "PL", "se": "SE", "dk": "DK", "fi": "FI", "ie": "IE", "pt": "PT", "cz": "CZ",
    "uk": "GB", "cn": "CN", "hk": "HK", "tw": "TW", "jp": "JP", "in": "IN", "au": "AU",
    "ca": "CA", "us": "US",
}
COUNTRY_WORDS = {
    "germany": "DE", "deutschland": "DE", "france": "FR", "italy": "IT", "spain": "ES",
    "netherlands": "NL", "china": "CN", "hong kong": "HK", "japan": "JP", "united states": "US",
}


def origin_country(sender, blob):
    """Best guess at where a parcel is shipped from. None if unknown."""
    _, addr = parseaddr(sender or "")
    domain = addr.split("@")[-1].lower() if "@" in addr else ""
    tld = domain.split(".")[-1] if domain else ""
    if tld in TLD_COUNTRY:
        return TLD_COUNTRY[tld]
    low = blob.lower()
    for word, code in COUNTRY_WORDS.items():
        if re.search(rf"\b{word}\b", low):
            return code
    return None


CARRIER_NAMES = {"evri": "Evri", "dhl": "DHL", "dpd": "DPD", "gls": "GLS",
                 "royal mail": "Royal Mail", "hermes": "Evri", "ups": "UPS", "fedex": "FedEx"}


def carrier_from_sender(sender):
    s = (sender or "").lower()
    for needle, name in CARRIERS.items():
        if needle in s:
            return name
    for needle, name in CARRIER_NAMES.items():
        if re.search(rf"\b{needle}\b", s):
            return name
    return None


# Shops whose parcels are fulfilled by someone else. Key = the sender's domain fragment.
# Example: ZAVA orders are shipped by shop-apotheke.
RETAILER_ALIASES = {
    "shop-apotheke": "ZAVA (via shop-apotheke)",
    "lucy and yak": "Lucy & Yak",
}


def retailer_from_sender(sender, subject=""):
    """Shop name = the sender's display name, unless the mail came from a carrier."""
    name, addr = parseaddr(sender or "")
    for frag, alias in RETAILER_ALIASES.items():
        if frag in addr.lower() or frag in (subject or "").lower():
            return alias
    if carrier_from_sender(sender):
        return None
    name = name.strip().strip('"')
    if name and not re.search(r"no.?reply|notification|donotreply|orders?@", name, re.I):
        return name
    domain = addr.split("@")[-1] if "@" in addr else ""
    return domain.split(".")[0].capitalize() if domain else None


def extract(sender, subject, body_text, body_html=None):
    """Return a dict of parcel fields found in one email. Missing values are None."""
    text = body_text or (html_to_text(body_html) if body_html else "")
    blob = f"{subject or ''}\n{text}"
    # Forwarded mail: the real sender is the "From:" line inside the body, not the forwarder.
    if re.match(r"\s*(fw|fwd)\s*:", subject or "", re.I):
        m = re.search(r"From:\s*(.+?)\s*\r?\n\s*Sent:", text or "")
        if m:
            sender = m.group(1).strip()
    low = blob.lower()

    status = None
    for name, pattern in STATUS_PATTERNS:
        if re.search(pattern, low):
            status = name
            break

    tracking = None
    m = TRACKING_RE.search(blob)
    if m:
        tracking = m.group(1)
    carrier = carrier_from_sender(sender)
    # Long digit runs are often phone or order numbers. Only trust them from a courier.
    if tracking and tracking.isdigit() and not carrier:
        tracking = None

    code = None
    m = PICKUP_CODE_RE.search(blob)
    if m:
        code = m.group(1) or m.group(2)

    urls = URL_RE.findall(blob)
    qr_url = next((u for u in urls if "qr" in u.lower()), None)
    pickup_url = next((u for u in urls if re.search(r"pick ?up|collect|locker|hold", u, re.I)), None)
    track_url = next((u for u in urls if re.search(r"track", u, re.I)), None)

    # Pickup locations are usually phrased as "collect from ..." or "held at ...".
    location = None
    m = re.search(r"(?:collect(?:ion)? (?:from|at)|held at|delivered to|left at)\s+([^\n.]{3,80})", blob, re.I)
    if not m:
        m = re.search(r"((?:filiale|abholstation|paketshop)[^\n.]{0,80})", blob, re.I)
    if m:
        location = m.group(1).strip()

    origin = origin_country(sender, blob)
    if origin in DOMESTIC_COUNTRIES:
        international = False
    elif origin is not None:
        international = True
    else:
        international = bool((carrier in INTERNATIONAL_CARRIERS) or INTERNATIONAL_RE.search(blob))

    return {
        "carrier": carrier,
        "retailer": retailer_from_sender(sender, subject),
        "tracking": tracking,
        "status": status,
        "pickup_code": code,
        "pickup_url": pickup_url,
        "qr_url": qr_url,
        "track_url": track_url,
        "location": location,
        "international": 1 if international else 0,
    }
