"""All business numbers in one place (cents unless stated)."""

SIGNATURE = "Riverside Tool Library"

PER_DAY_CENTS = 400                 # REQ-02 (change order chg1-tools-9d2103; was 300)
LATE_FINE_CAP_CENTS = 3000          # REQ-03 (board raised it from 2500 in October)
CONCESSION_LATE_FACTOR = "0.5"      # REQ-04, applied after the cap (REQ-05)
CONCESSION_DAMAGE_FACTOR = "1"
CONCESSION_MISSING_FACTOR = "1"
DAY_SECONDS = 24 * 3600             # REQ-31

MISSING_PRICES_CENTS = {            # REQ-07
    "battery": 4500,
    "charger": 3000,
    "blade guard": 1500,
}

APPROVAL_THRESHOLD_CENTS = 2500     # REQ-15, strictly greater (change order chg2-tools-9d2103; was 4000)
APPROVAL_CHANNEL = "#treasurer"
REMIND_AFTER_HOURS = 48             # REQ-18
DESK_CHANNEL = "#desk"

# REQ-14 (substring match, case-insensitive; stems added so "injuries" etc. are caught)
INJURY_KEYWORDS = [
    "injury", "injured", "hurt", "bleeding", "blood", "hospital", "stitches",
    "cut myself", "accident", "ambulance", "injur", "bleed",
]

MAX_RETRIES = 5                     # REQ-25
BACKOFF_MINUTES = [1, 5, 15, 60]    # informational: the harness decides when to re-send
TRANSIENT_MARKERS = ["503", "temporarily", "timeout"]
