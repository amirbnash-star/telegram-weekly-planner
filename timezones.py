"""Turn what someone says about where they are into a time zone name."""

import unicodedata
from zoneinfo import available_timezones

# Buttons: (label, zone). Anywhere else can be typed.
COMMON = [
    ("Los Angeles", "America/Los_Angeles"), ("Denver", "America/Denver"), ("Chicago", "America/Chicago"),
    ("New York", "America/New_York"), ("London", "Europe/London"), ("Berlin", "Europe/Berlin"),
    ("Lagos", "Africa/Lagos"), ("Dubai", "Asia/Dubai"), ("India", "Asia/Kolkata"),
    ("Singapore", "Asia/Singapore"), ("Tokyo", "Asia/Tokyo"), ("Sydney", "Australia/Sydney"),
]

# Big places the zone database doesn't list, and abbreviations people use for "my time, summer and winter".
# "EST" and "GMT" also exist as zones that never change their clocks, so they are set here on purpose.
NICKNAMES = {
    "uk": "Europe/London", "england": "Europe/London", "scotland": "Europe/London", "wales": "Europe/London",
    "manchester": "Europe/London", "birmingham": "Europe/London", "edinburgh": "Europe/London",
    "glasgow": "Europe/London", "gmt": "Europe/London", "bst": "Europe/London",
    "est": "America/New_York", "edt": "America/New_York", "nyc": "America/New_York", "boston": "America/New_York",
    "miami": "America/New_York", "atlanta": "America/New_York", "philadelphia": "America/New_York",
    "houston": "America/Chicago", "dallas": "America/Chicago", "austin": "America/Chicago",
    "mst": "America/Denver", "pst": "America/Los_Angeles", "pdt": "America/Los_Angeles",
    "california": "America/Los_Angeles", "san francisco": "America/Los_Angeles", "seattle": "America/Los_Angeles",
    "las vegas": "America/Los_Angeles", "san diego": "America/Los_Angeles",
    "montreal": "America/Toronto", "ottawa": "America/Toronto", "calgary": "America/Edmonton",
    "germany": "Europe/Berlin", "munich": "Europe/Berlin", "hamburg": "Europe/Berlin", "france": "Europe/Paris",
    "spain": "Europe/Madrid", "barcelona": "Europe/Madrid", "italy": "Europe/Rome", "milan": "Europe/Rome",
    "netherlands": "Europe/Amsterdam", "ireland": "Europe/Dublin", "geneva": "Europe/Zurich",
    "india": "Asia/Kolkata", "ist": "Asia/Kolkata", "mumbai": "Asia/Kolkata", "delhi": "Asia/Kolkata",
    "new delhi": "Asia/Kolkata", "bangalore": "Asia/Kolkata", "chennai": "Asia/Kolkata",
    "pakistan": "Asia/Karachi", "lahore": "Asia/Karachi", "abu dhabi": "Asia/Dubai", "uae": "Asia/Dubai",
    "beijing": "Asia/Shanghai", "china": "Asia/Shanghai", "nigeria": "Africa/Lagos", "abuja": "Africa/Lagos",
    "kenya": "Africa/Nairobi", "south africa": "Africa/Johannesburg", "cape town": "Africa/Johannesburg",
    # countries: older zone lists name these directly, newer ones leave them out
    "japan": "Asia/Tokyo", "turkey": "Europe/Istanbul", "egypt": "Africa/Cairo", "iran": "Asia/Tehran",
    "israel": "Asia/Jerusalem", "poland": "Europe/Warsaw", "portugal": "Europe/Lisbon", "cuba": "America/Havana",
    "iceland": "Atlantic/Reykjavik", "libya": "Africa/Tripoli",
    "canberra": "Australia/Sydney", "new zealand": "Pacific/Auckland", "wellington": "Pacific/Auckland",
}

_REGIONS = {"Africa", "America", "Antarctica", "Arctic", "Asia", "Atlantic", "Australia", "Europe", "Indian", "Pacific"}
_index = {}


def _norm(text):
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return " ".join(plain.replace("_", " ").replace("-", " ").split())


def _zones():
    """normalised name → zone, for full names ("europe/paris"), cities ("paris") and countries ("japan")."""
    if not _index:
        for z in sorted(available_timezones(), key=lambda z: (z.count("/"), z)):
            # no "/" means a country ("Japan") or a fixed offset ("EST", "UTC", "Zulu"): keep only countries
            country = "/" not in z and len(z) > 3 and z.isalpha() and z not in ("Zulu", "Universal", "Greenwich",
                                                                                "Factory", "localtime")
            if country or z.split("/")[0] in _REGIONS:
                _index.setdefault(_norm(z), z)
                _index.setdefault(_norm(z.split("/")[-1]), z)
    return _index


def find(text):
    """'New York', 'são paulo', 'Seattle, USA', 'Europe/Paris' → zone name, or None if unsure."""
    name = _norm(text[:100].split(",")[0])
    return NICKNAMES.get(name) or _zones().get(name) if name else None


def place(zone):
    """'America/New_York' → 'New York'."""
    return next((label for label, z in COMMON if z == zone), zone.split("/")[-1].replace("_", " "))
