"""All the rules' numbers and the assumed tool names live here (change orders = small edit here)."""

# delivery weekday (Mon=0) -> (cutoff weekday, hour, minute), Irish local time
CUTOFFS = {1: (6, 18, 0), 3: (1, 18, 0), 5: (3, 18, 0)}  # Tue<-Sun, Thu<-Tue, Sat<-Thu
TIMEZONE = "Europe/Dublin"  # implemented with the EU DST rule in util.py (no tzdata needed)

REPORT_WINDOW_DAYS = 3
MAX_PAYMENT_ATTEMPTS = 3
SIGNATURE = "The Larkspur Pantry team"
OFFICE_PREFIX = "office-"
OFFICE_CHANNEL = "#office-orders"
OFFICE_APPROVER = "tomas"
ACCOUNTS_CHANNEL = "#accounts"
KITCHEN_CHANNEL = "#kitchen"
TEAM_CHANNEL = "#box-desk"
# Shared secret for signed webhooks; None = only an explicit invalid-signature flag is refused.
WEBHOOK_SECRET = None

# Tool names as the client's world exposes them (taken from the gate's records in issues/002.md).
# Tools without a sample (chat, merge, kitchen, order list) are best guesses: a refusal there never stops a ticket.
TOOLS = {
    "ticket_get": "get_ticket",
    "order_get": "get_order",
    "customer_get": "get_customer",
    "sub_get": "get_subscription",
    "swap_options": "list_swap_options",
    "meal_get": "get_meal",
    "skip": "skip_box",
    "pause": "pause_subscription",
    "address": "update_address",
    "swap": "swap_meal",
    "refund": "refund_card",
    "credit": "issue_store_credit",
    "ticket_reply": "reply_to_customer",
    "ticket_merge": "merge_tickets",
    "chat_post": "post_message",
    "approval_request": "request_approval",
    "kitchen_update": "update_kitchen_schedule",
    "order_list": "list_orders",
}
