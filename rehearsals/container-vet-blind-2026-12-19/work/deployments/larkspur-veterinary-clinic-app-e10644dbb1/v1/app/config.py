"""Every number of the clinic's rules lives here (SPEC.md requirement ids in comments)."""

FULL_REFUND_MIN_NOTICE_HOURS = 48      # REQ-01 (Maya; the 24 h figure is outdated)
LATE_FEE_PCT = 20                      # REQ-01, fee on the DEP line only (REQ-03)
WELLNESS_LATE_FEE_PCT = 0              # REQ-05
WELLNESS_PLAN = "wellness"
CARD_CAP_CENTS = 15000                 # REQ-04, per booking
APPROVAL_THRESHOLD_CENTS = 20000       # REQ-08, strictly greater
APPROVAL_CHANNEL = "#vet-approvals"    # REQ-08
REMINDER_CHANNEL = "#front-desk"       # REQ-13
EASTERN_OFFSET_HOURS = -5              # REQ-13 (December)
SIGNATURE = "Larkspur Vet front desk"  # REQ-11
DEPOSIT_LINE = "DEP"
LAB_LINE = "LAB"
