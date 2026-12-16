"""All business numbers in one place."""

PER_DAY_CENTS = 2000
FREE_DAYS_MEMBER = 1
FREE_DAYS_NON_MEMBER = 0
APPROVAL_THRESHOLD_CENTS = 7500  # approval needed when kept is strictly greater
MISSING_ITEM_CENTS = {"helmet": 2500, "lock": 4000}
APPROVAL_CHANNEL = "#rental-approvals"
FLEET_CHANNEL = "#fleet"
SIGNATURE = "Pine Valley Bikes"
MAX_REFUND_ATTEMPTS = 2  # first try + exactly one retry (the harness re-sends later)
SAFETY_KEYWORDS = ["crash", "hurt", "injur", "accident", "ambulance", "hospital", "bleed", "fell off"]
APPROVE_WORDS = ["approve", "approved", "yes", "ok", "accept", "accepted"]
OUTAGE_MARKERS = ["503", "temporarily", "timeout"]
SAME_RUN_WINDOW_SECONDS = 12 * 3600  # nightly runs closer than this are the same run
