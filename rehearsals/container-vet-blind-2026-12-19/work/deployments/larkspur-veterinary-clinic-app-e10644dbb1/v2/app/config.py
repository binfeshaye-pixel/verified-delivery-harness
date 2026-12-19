"""Every number of the clinic's rules lives here (SPEC.md requirement ids in comments)."""

FULL_REFUND_MIN_NOTICE_HOURS = 48      # REQ-01 (Maya; the 24 h figure is outdated)
LATE_FEE_PCT = 20                      # REQ-01, fee on the DEP line only (REQ-03)
WELLNESS_LATE_FEE_PCT = 0              # REQ-05
WELLNESS_PLAN = "wellness"
CARD_CAP_CENTS = 12000                 # REQ-04, per booking (tickets created on/after CHANGE_DATE)
OLD_CARD_CAP_CENTS = 15000             # REQ-04, tickets created before CHANGE_DATE
SHORT_NOTICE_HOURS = 12                # REQ-01 (chg-vet-e10644)
SHORT_NOTICE_LATE_FEE_PCT = 50         # REQ-01 (chg-vet-e10644), on/after CHANGE_DATE only
CHANGE_DATE = (2026, 12, 18)           # chg-vet-e10644: first day of the new rules (by ticket created_at)
APPROVAL_THRESHOLD_CENTS = 20000       # REQ-08, strictly greater
APPROVAL_CHANNEL = "#vet-approvals"    # REQ-08
REMINDER_CHANNEL = "#front-desk"       # REQ-13
EASTERN_OFFSET_HOURS = -5              # REQ-13 (December)
SIGNATURE = "Larkspur Vet front desk"  # REQ-11
DEPOSIT_LINE = "DEP"
LAB_LINE = "LAB"
