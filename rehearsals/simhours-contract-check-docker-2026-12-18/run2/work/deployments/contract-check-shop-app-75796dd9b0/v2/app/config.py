"""All the rules' numbers and wording in one place (change orders edit this file only)."""

SHOP_NAME = "Contract check shop"
OWNER_CHANNEL = "owner"
APPROVALS_CHANNEL = "#approvals"  # REQ-17: notification of every refund (not an approval step)
CURRENCY_PREFIX = ""            # e.g. "$"; empty = plain "10.00"
APPROVAL_THRESHOLD_CENTS = None  # REQ-05: no threshold given -> never ask for approval
MAX_REFUNDS_PER_ORDER = 1        # REQ-04
SCHEDULED_JOBS = []              # REQ-16: none

REFUND_WORDS = ("refund", "money back", "reimburse", "give back my money", "chargeback",
                "charge back", "get my money", "pay me back", "repay")
FURTHER_WORDS = ("further", "another", "again", "second", "additional", "earlier", "previous", "also")
CREDIT_WORDS = ("store credit", "credit note", "voucher", "shop credit", "gift card")
OUTAGE_WORDS = ("503", "temporarily", "timeout")
FAILED_WORDS = ("failed", "failure", "declined", "error", "rejected", "reversed", "returned")
SETTLED_WORDS = ("settled", "succeeded", "success", "paid", "completed", "complete")
APPROVED_WORDS = ("approved", "approve", "granted", "accepted", "yes")
REJECTED_WORDS = ("rejected", "reject", "denied", "deny", "declined", "refused", "no")

REPLY_REFUND = ("Hello,\n\nWe have started a refund of {amount} for order {order} back to your original card. "
                "Please note it may take some time to settle on your statement.\n\n"
                "Kind regards,\n{shop}")
REPLY_TOO_MUCH = ("Hello,\n\nThank you for your message. We are sorry, but the amount you asked for ({amount}) "
                  "cannot be refunded as asked for order {order}. Our owner will look at your request "
                  "and get back to you.\n\nKind regards,\n{shop}")
REPLY_ASK = ("Hello,\n\nThank you for your message. To refund you we need a little more information: {what}. "
             "Please reply with the details.\n\nKind regards,\n{shop}")
REPLY_REJECTED = ("Hello,\n\nWe are sorry, but the refund you asked for cannot be made. "
                  "Our owner will keep your ticket open and follow up.\n\nKind regards,\n{shop}")
