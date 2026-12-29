"""Heuristic extraction of delivery details from an email.

Carrier and retailer emails vary a lot, so this is deliberately simple and
returns only what it can find. Unknown fields are None, and store.save
never overwrites a stored value with None.
"""
import html
import re
import urllib.parse
from email.utils import parseaddr

from config import HOME_COUNTRIES, RETAILER_ALIASES

# Only mail from this date on is considered. Older mail is not relevant.
START_DATE = "2026-12-18"

# Payments and refunds mention shipping words ("Rückzahlung ... ist unterwegs") but aren't parcels.
NOT_PARCEL_SENDER_RE = re.compile(r"paypal|klarna", re.I)
NOT_PARCEL_SUBJECT_RE = re.compile(r"rückzahlung|erstattung|refund|überwie|zahlung|payment|paid out", re.I)

# Courier sender domains. Matched as substrings of the sender's address.
# The keys also build the Gmail search, so a new courier only needs adding here.
CARRIER_DOMAINS = {
    "evri.com": "Evri", "hermesworld.com": "Evri", "myhermes.de": "Evri",
    "dhl.com": "DHL", "dhl.de": "DHL", "dhl.co.uk": "DHL", "deutschepost.de": "Deutsche Post",
    "dpd.co.uk": "DPD", "dpd.com": "DPD", "dpd.de": "DPD", "dpdgroup.com": "DPD",
    "gls-group.eu": "GLS", "gls-group.com": "GLS", "gls-pakete.de": "GLS",
    "royalmail.com": "Royal Mail", "parcelforce.com": "Parcelforce", "yodel.co.uk": "Yodel",
    "fedex.com": "FedEx", "ups.com": "UPS", "usps.com": "USPS", "tnt.com": "TNT",
    "postnl.nl": "PostNL", "chronopost.fr": "Chronopost", "colissimo.fr": "Colissimo",
    "laposte.fr": "La Poste", "poste.it": "Poste Italiane", "correos.es": "Correos",
    "canadapost": "Canada Post", "auspost.com.au": "Australia Post", "japanpost.jp": "Japan Post",
    "aramex.com": "Aramex", "sfexpress.com": "SF Express", "cainiao.com": "Cainiao",
    "yunexpress.com": "YunExpress", "4px.com": "4PX", "packeta.com": "Packeta",
}

# Courier names, matched as whole words. Used for display names and, as a fallback,
# for names mentioned in the body ("Carrier: Cainiao").
CARRIER_NAMES = {
    "evri": "Evri", "hermes": "Evri", "dhl": "DHL", "dpd": "DPD", "gls": "GLS",
    "royal mail": "Royal Mail", "fedex": "FedEx", "ups": "UPS", "usps": "USPS", "tnt": "TNT",
    "postnl": "PostNL", "chronopost": "Chronopost", "colissimo": "Colissimo",
    "deutsche post": "Deutsche Post", "canada post": "Canada Post", "australia post": "Australia Post",
    "cainiao": "Cainiao", "yanwen": "Yanwen", "china post": "China Post", "epacket": "ePacket",
    "yunexpress": "YunExpress", "4px": "4PX", "sf express": "SF Express",
    "parcelforce": "Parcelforce", "yodel": "Yodel", "aramex": "Aramex", "japan post": "Japan Post",
    "packeta": "Packeta",
}

# Carriers that usually mean a parcel crossing a border.
INTERNATIONAL_CARRIERS = {"DHL", "FedEx", "UPS", "USPS", "TNT", "Cainiao", "YunExpress", "4PX",
                          "SF Express", "Yanwen", "China Post", "ePacket", "Aramex", "Japan Post"}
INTERNATIONAL_RE = re.compile(
    r"\b(international|customs|import (duty|duties|vat)|duties and taxes|outside the uk|from abroad)\b",
    re.I,
)

# English and German phrasing. Checked in order; first match wins.
STATUS_PATTERNS = [
    # "collected by the carrier" means the courier took it from the seller: that's shipping, not pickup.
    ("shipped", r"\bcollected by (the |a |your )?(local )?(carrier|courier|driver|dhl|dpd|gls|evri|hermes|ups|fedex|royal mail|post)\b"
                r"|\bwith (the )?(local )?(carrier|courier)\b|\bin your country\b|\bleft (the )?(warehouse|facility|hub)\b"),
    ("collected", r"\b(collected|picked up|abgeholt)\b"),
    ("ready_for_pickup", r"\b(ready for (pick ?up|collection)|available for (pick ?up|collection)|waiting for (you|collection)|"
                         r"zur abholung bereit|abholbereit|bereit zur abholung|zur abholung|packstation|paketshop|filiale|abholstation)\b"),
    # "expected to arrive ... delivered by" is an in-transit notice, not a delivery.
    ("shipped", r"\b(handed (over|to)|in preparation|expected to arrive|verladen|in vorbereitung)\b"),
    # "delivered to a ParcelShop" / "have your parcel delivered" are adverts, not deliveries.
    ("delivered", r"\b(has been delivered|was delivered|wurde zugestellt|zugestellt)\b|(?<!your parcel )\bdelivered\b(?! (to|by)\b)"),
    # "let you know when it's out for delivery" is a future notice, not the event.
    ("out_for_delivery", r"\b((?<!know when it's )(?<!know when it is )out for delivery|in zustellung|kommt heute)\b"),
    ("shipped", r"\b(shipped|dispatched|on its way|on the way|in transit|versendet|unterwegs|auf dem weg|versand|"
                r"sortierung|sortiert|im briefzentrum|bearbeitet|at customs|cleared customs|left the .{0,20}region)\b"),
    ("ordered", r"\b(order confirmed|thank you for your order|order placed|vielen dank für ihre bestellung|bestellbestätigung)\b"),
]

TRACKING_RE = re.compile(r"\b(1Z[0-9A-Z]{16}|[A-Z]{2}\d{9}GB|\d{10,22})\b")
# A number after a label ("Tracking number: LP00123456789CN") in any format.
LABELLED_TRACKING_RE = re.compile(
    r"(?:tracking(?: number| no\.?| code| id)?|package|shipment|sendungsnummer|tracking-?nummer)\s*[:#\-]?\s*([A-Z0-9]{8,30})\b",
    re.I,
)
# "Order 8123456789012345", "Order #AE-1234567", "Bestellnummer: 123456".
# Must contain a digit, so "order placed" and "order has shipped" don't match.
ORDER_RE = re.compile(
    r"(?:\border\b|bestell(?:ung|nummer|nr))\s*(?:number|no\.?|nr\.?|id)?\s*[:#\-]?\s*#?\s*"
    r"((?=[A-Z0-9\-]*\d)[A-Z0-9][A-Z0-9\-]{5,})",
    re.I,
)
# Courier tracking links carry the parcel number: .../track/parcel/H07F3C0001073306/details
# (also the Globaleco form: .../track/H07F3C0001073306)
EVRI_LINK_RE = re.compile(r"track(?:/|%2F)(?:parcel(?:/|%2F))?((?=[A-Z0-9]*\d)[A-Z0-9]{8,30})\b", re.I)
PICKUP_CODE_RE = re.compile(
    r"(?:pick ?up|collection|access|verification|security|delivery)\s+code\s*[:\-]?\s*([A-Z0-9][A-Z0-9\-]{3,11})"
    r"|(?:abholcode|abholnummer|code zur abholung)\s*[:\-]?\s*([A-Z0-9][A-Z0-9\-]{3,11})",
    re.I,
)
URL_RE = re.compile(r"https?://[^\s\"'<>)]+")


# Tracking page for each courier, used when an email didn't include a link.
# {} is replaced by the tracking number.
DEFAULT_TRACK_LINKS = {
    "DHL": "https://www.dhl.de/de/privatkunden/pakete-empfangen/verfolgen.html?piececode={}",
    "Evri": "https://www.evri.com/track/parcel/{}/details",
}


def default_track_link(carrier, tracking):
    """Tracking page for a parcel when no link was found in its emails. None if the courier isn't known."""
    template = DEFAULT_TRACK_LINKS.get(carrier)
    if not template or not tracking:
        return None
    return template.format(tracking)


def clean_url(url):
    """Shorten a link from an email. Email trackers wrap the real address in a redirect
    (the part between /L0/ and /1/), and utm_* parameters only add noise. Returns the plain address."""
    if not url:
        return None
    m = re.search(r"/L0/(.+?)/1/", url)
    if m:
        url = urllib.parse.unquote(m.group(1))
    parts = urllib.parse.urlsplit(url)
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
             if not k.startswith("utm_")]
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path,
                                    urllib.parse.urlencode(query), ""))


def status_from_text(text):
    """Status implied by one line of tracking text, or None."""
    low = (text or "").lower()
    for name, pattern in STATUS_PATTERNS:
        if re.search(pattern, low):
            return name
    return None


def html_to_text(raw):
    raw = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</p>|</tr>|</div>", "\n", raw)
    text = re.sub(r"<[^>]+>", " ", raw)
    return re.sub(r"[ \t]+", " ", html.unescape(text))


# Parcels from these countries are domestic. Configured with HOME_COUNTRIES in .env.
DOMESTIC_COUNTRIES = HOME_COUNTRIES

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


def carrier_from_sender(sender):
    """Courier name if the mail came from a courier's address or is signed with its name."""
    _, addr = parseaddr(sender or "")
    haystack = addr.lower() if addr else (sender or "").lower()
    for needle, name in CARRIER_DOMAINS.items():
        if needle in haystack:
            return name
    s = (sender or "").lower()
    for needle, name in CARRIER_NAMES.items():
        if re.search(rf"\b{re.escape(needle)}\b", s):
            return name
    return None


def carrier_from_body(blob):
    """Courier named in the body, e.g. 'Carrier: Cainiao'. Used only when the sender isn't a courier."""
    low = blob.lower()
    for needle, name in CARRIER_NAMES.items():
        if re.search(rf"\b{re.escape(needle)}\b", low):
            return name
    return None


# Shops whose parcels are fulfilled by someone else are listed in retailers.json (see config.py).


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

    # The subject is the reliable signal ("Dispatched: ...", "Your parcel has been delivered").
    # Bodies often include a progress tracker listing every step ("Ordered · Dispatched · Delivered"),
    # so the body is only used when the subject says nothing.
    status = status_from_text(subject) or status_from_text(low)

    order_no = None
    m = ORDER_RE.search(blob)
    if m:
        order_no = m.group(1).upper()

    tracking = None
    labelled = False
    link_numbers = [n.upper() for n in EVRI_LINK_RE.findall(blob)]
    m = EVRI_LINK_RE.search(blob)
    if m:
        tracking, labelled = m.group(1).upper(), True
    m = None if tracking else LABELLED_TRACKING_RE.search(blob)
    if m and not m.group(1).isalpha():
        tracking, labelled = m.group(1).upper(), True
    else:
        m = TRACKING_RE.search(blob)
        if m:
            tracking = m.group(1)
    carrier = carrier_from_sender(sender) or carrier_from_body(blob)
    # Unlabelled long digit runs are often phone or order numbers. Only trust them from a
    # courier, and never when they're the order number itself. A labelled number is trusted.
    if tracking and tracking.isdigit() and not labelled and (not carrier or tracking == order_no):
        tracking = None
    if tracking and tracking == order_no:
        tracking = None

    code = None
    m = PICKUP_CODE_RE.search(blob)
    if m:
        code = m.group(1) or m.group(2)

    urls = URL_RE.findall(blob)
    qr_url = clean_url(next((u for u in urls if "qr" in u.lower()), None))
    pickup_url = clean_url(next((u for u in urls if re.search(r"pick ?up|collect|locker|hold", u, re.I)), None))
    track_url = clean_url(next((u for u in urls if re.search(r"track", u, re.I)), None))

    # Pickup locations are usually phrased as "collect from ..." or "held at ...".
    location = None
    m = re.search(r"(?:collect(?:ion)? (?:from|at)|held at|delivered to|left at)\s+([^\n.]{3,80})", blob, re.I)
    if not m:
        m = re.search(r"((?:filiale|abholstation|paketshop)[^\n.]{0,80})", blob, re.I)
    if m:
        location = m.group(1).strip()
        # Courier disclaimers ("... leider nicht berücksichtigt") are not places.
        if re.search(r"leider|nicht berücksichtigt|kann nicht|not (be )?(considered|possible)", location, re.I):
            location = None

    origin = origin_country(sender, blob)
    if origin in DOMESTIC_COUNTRIES:
        international = False
    elif origin is not None:
        international = True
    else:
        international = bool((carrier in INTERNATIONAL_CARRIERS) or INTERNATIONAL_RE.search(blob))

    if NOT_PARCEL_SENDER_RE.search(sender or "") or NOT_PARCEL_SUBJECT_RE.search(subject or ""):
        status, tracking, code = None, None, None

    return {
        "carrier": carrier,
        "retailer": retailer_from_sender(sender, subject),
        "tracking": tracking,
        "order_no": order_no,
        "link_numbers": link_numbers,
        "status": status,
        "pickup_code": code,
        "pickup_url": pickup_url,
        "qr_url": qr_url,
        "track_url": track_url,
        "location": location,
        "international": 1 if international else 0,
    }
