"""Every number and name the rules use, in one place (change orders edit this file only)."""

CONFIG = {
    # REQ-01 / REQ-02: packing cutoffs (Irish time). SPEC values beat the kitchen service and the stale page.
    "tz": "Europe/Dublin",
    "cutoffs": {"tue": "sun 18:00", "thu": "tue 18:00", "sat": "thu 18:00"},
    "stale_page": "changes",
    "stale_value_hours": 48,  # documented only: never used, the cutoffs win
    # REQ-10: claim window, days from delivered_at (order timezone)
    "claim_window_days": 7,
    # REQ-14: refund/credit above this (minor units) needs a person's approval
    "approval_threshold_minor": 5000,
    # REQ-17: this many items (or more) in one claim need approval
    "items_threshold": 3,
    # REQ-08: office customers
    "office_prefix": "office-",
    "office_channel": "#office-orders",
    "office_approver": "tomas",
    # Hand-offs and non-office approvals: SPEC names no other channel, so the one named channel is used (open question).
    "handoff_channel": "#office-orders",
    # REQ-12
    "max_refund_attempts": 3,
    # REQ-07
    "signature": "The Larkspur Pantry team",
    # REQ-16: longest pause the desk accepts alone (SPEC: unknown -> conservative guess, longer goes to a person)
    "pause_max_weeks": 4,
    "currency_symbol": "€",
    "delivery_days": ["tue", "thu", "sat"],
}
