"""All the rules' numbers in one place (change orders edit this file only)."""

FULL_REFUND_NOTICE_HOURS = 48      # REQ-01 (Maya; Jun's 24 is stale)
LATE_FEE_PERCENT = 20              # REQ-02, on the DEP line only (12h..48h notice)
LATE_FEE_PERCENT_UNDER_SHORT = 50  # REQ-02 (chg-vet-0acb86): notice under SHORT_NOTICE_HOURS
SHORT_NOTICE_HOURS = 12
LEGACY_LATE_FEE_PERCENT = 20       # tickets created before CHANGE_DATE: 20% for any notice < 48h
CHANGE_DATE = "2026-12-18"         # chg-vet-0acb86 applies to tickets created on/after (clinic local date)
WELLNESS_PLAN = "wellness"         # REQ-05: no late fee
WELLNESS_FEE_PERCENT = 0
CARD_CAP_CENTS = 12000             # REQ-06 per booking (chg-vet-0acb86)
LEGACY_CARD_CAP_CENTS = 15000      # tickets created before CHANGE_DATE
APPROVAL_THRESHOLD_CENTS = 20000   # REQ-07 strictly greater
APPROVAL_CHANNEL = "#vet-approvals"
REMINDER_CHANNEL = "#front-desk"   # REQ-13
CLINIC_UTC_OFFSET_HOURS = -5       # REQ-16 (US Eastern in December)
MAX_RETRIES = 5                    # REQ-21
SIGNATURE = "Larkspur Vet front desk"

# REQ-10: complaints about care, or any mention of a lawyer / legal action
HANDOFF_KEYWORDS = (
    r"lawyer", r"attorney", r"solicitor", r"legal", r"lawsuit", r"\bsue\b", r"\bsuing\b",
    r"\bsued\b", r"malpractice", r"negligen", r"complain", r"botched", r"mistreat",
    r"neglect", r"\bdied\b", r"\bdead\b", r"\bdeath\b", r"killed", r"your fault", r"poor care", r"bad care",
    r"(no|not|never|without|improper|proper|poor|bad|lack of|lacking)\W+(\w+\W+){0,3}care\b",
    r"care\W+(\w+\W+){0,2}(was|were|is)\W+(\w+\W+){0,2}(poor|bad|terrible|awful|inadequate|lacking)",
    r"\blimp", r"\binjur", r"\bhurt\b", r"\bharm", r"\bwors[et]n?\b.{0,20}\b(after|since)\b",
    r"\bmistake", r"\bmisdiagnos", r"\bincompeten", r"\bunprofessional", r"\bunacceptable",
    r"\bgot sick\b", r"\bsick after\b", r"\bcame home\b.{0,40}\b(sick|ill|limp|hurt|pain|bleed)",
    r"\bsue\b", r"\bcourt\b", r"\breport you\b", r"\bvet board\b", r"\bcomplaint\b",
)
