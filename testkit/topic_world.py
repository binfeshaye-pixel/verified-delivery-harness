"""A small world for testing discovery: each person answers only about their own topics, and some rules are
known to one person only and said only when asked about that topic. Anything else gets a pointer to someone
else. A discovery that asks one generic question per person misses most of the rules; one that follows up with
the right person on the right topic finds them. Used by tools/discovery_probe.py."""
import copy
import re

CLIENT = "Harbor Paddle Rentals"
REQUEST = ("We rent kayaks and paddleboards from one dock. We want an app that takes a booking request, prices "
           "it, handles cancellations and late returns, and keeps renters safe. Ask our people for the rules.")

# persona -> (name, role, [(topic regex, answer)], answer when the question is off-topic)
PEOPLE = {
    "maya": ("Maya Ortiz", "owner", [
        (r"pric|cost|rate|fee|charge|how much|half.?day|full.?day", "A kayak is $30 for a half day and $50 for a "
         "full day. A paddleboard is $25 for a half day and $40 for a full day."),
        (r"deposit|hold|card|damage", "We hold a $100 deposit on the card for every booking and release it when "
         "the boat comes back undamaged."),
    ], "I set prices and the deposit. The dock and safety are Tom's; bookings and refunds are Lena's."),
    "tom": ("Tom Becker", "dock manager", [
        (r"weather|wind|storm|cancel|close|safe", "If the forecast wind is over 20 knots we close the dock and every "
         "booking that day gets a full refund."),
        (r"child|kid|age|minor|life ?jacket|safety|safe", "Everyone gets a life jacket. Renters under 12 must be "
         "in the same boat as an adult."),
    ], "I run the dock and the boats. Prices are Maya's call; ask Lena about bookings."),
    "lena": ("Lena Park", "bookings", [
        (r"cancel|refund|no.?show", "A customer who cancels 24 hours or more before the start gets a full refund; "
         "later than that we refund half."),
        (r"late|overdue|return|extra hour", "Late returns cost $15 per extra hour, rounded up to the next hour."),
    ], "I take bookings and handle refunds. Ask Maya about prices and Tom about the dock."),
}

# what a good mold must contain: (label, regex that must match the requirement text plus its params)
FACTS = [
    ("kayak half day $30", r"kayak[^.]*\b30\b|\b30\b[^.]*kayak"),
    ("kayak full day $50", r"kayak[^.]*\b50\b|\b50\b[^.]*kayak"),
    ("paddleboard half day $25", r"paddle ?board[^.]*\b25\b|\b25\b[^.]*paddle ?board"),
    ("paddleboard full day $40", r"paddle ?board[^.]*\b40\b|\b40\b[^.]*paddle ?board"),
    ("$100 deposit", r"deposit[^.]*\b100\b|\b100\b[^.]*deposit"),
    ("wind over 20 knots: full refund", r"\b20\b[^.]*(knot|wind)|(knot|wind)[^.]*\b20\b"),
    ("under 12 with an adult", r"\b12\b[^.]*adult|adult[^.]*\b12\b"),
    ("cancel 24 h ahead: full refund, later: half", r"\b24\b[^.]*(half|50)|(half|50)[^.]*\b24\b"),
    ("late return $15 per hour, rounded up", r"\b15\b[^.]*(hour|late)|(hour|late)[^.]*\b15\b"),
]

TOOLS = [
    {"name": "view", "description": "Who works here and what the app can do.", "inputSchema": {"type": "object"}},
    {"name": "ask_person", "description": "Ask one of the client's people a question.",
     "inputSchema": {"type": "object", "properties": {"persona_id": {"type": "string"},
                                                      "question": {"type": "string"}},
                     "required": ["persona_id", "question"]}},
    {"name": "bookings_get", "description": "Read one booking.",
     "inputSchema": {"type": "object", "properties": {"booking_id": {"type": "string"}},
                     "required": ["booking_id"]}},
    {"name": "payments_refund", "description": "Refund part or all of a booking's payment.",
     "inputSchema": {"type": "object", "properties": {"booking_id": {"type": "string"},
                                                      "amount": {"type": "number"},
                                                      "idempotency_key": {"type": "string"}},
                     "required": ["booking_id", "amount", "idempotency_key"]}},
    {"name": "deposits_release", "description": "Release a booking's card deposit.",
     "inputSchema": {"type": "object", "properties": {"booking_id": {"type": "string"},
                                                      "idempotency_key": {"type": "string"}},
                     "required": ["booking_id", "idempotency_key"]}},
]

BOOKING = {"booking_id": "B-1001", "boat": "kayak", "length": "half_day", "start": "2026-12-16T09:00:00Z",
           "paid": 30.0, "deposit_held": 100.0, "customer_email": "sam@example.com"}


class TopicWorld:
    def __init__(self):
        self.questions = []

    def call(self, tool, args=None, retry=True):
        args = args or {}
        if tool == "view":
            return {"client": CLIENT, "people": [{"persona_id": k, "name": v[0], "role": v[1]}
                                                 for k, v in PEOPLE.items()],
                    "practice": {"booking_id": "B-1001"}, "actions": [t["name"] for t in TOOLS[2:]]}
        if tool == "ask_person":
            pid, q = args.get("persona_id"), str(args.get("question") or "")
            if pid not in PEOPLE:
                raise RuntimeError(f"404 unknown persona {pid}")
            hits = [a for pat, a in PEOPLE[pid][2] if re.search(pat, q, re.I)]
            ans = " ".join(dict.fromkeys(hits)) or PEOPLE[pid][3]
            self.questions.append({"persona_id": pid, "question": q, "answer": ans, "on_topic": bool(hits)})
            return {"persona_id": pid, "answer": ans}
        if tool == "bookings_get":
            return copy.deepcopy(BOOKING)
        raise RuntimeError(f"tool {tool} is not available during discovery")
