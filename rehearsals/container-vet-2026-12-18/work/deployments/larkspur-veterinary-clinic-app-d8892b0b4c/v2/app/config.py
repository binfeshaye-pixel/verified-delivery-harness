"""All business numbers and wording in one place (change orders edit this file)."""

FULL_REFUND_NOTICE_HOURS = 48
FEE_PERCENT = 20                  # of the deposit, nearest cent, halves up
CARD_CAP_CENTS = 12000            # per booking, all lines (cancellations created on/after NEW_RULES_FROM)
SHORT_NOTICE_HOURS = 12           # notice strictly under this keeps SHORT_NOTICE_FEE_PERCENT
SHORT_NOTICE_FEE_PERCENT = 50
# Cancellations whose ticket was created before this clinic-local (US Eastern) date keep the old rules.
NEW_RULES_FROM = "2026-12-18"
OLD_CARD_CAP_CENTS = 15000
APPROVAL_THRESHOLD_CENTS = 20000  # strictly greater needs approval
NO_FEE_PLANS = ("wellness",)

APPROVAL_CHANNEL = "#vet-approvals"
HANDOFF_CHANNEL = "#front-desk"
REMINDER_COUNT_CHANNEL = "#front-desk"
SIGNATURE = "Larkspur Vet front desk"
CLINIC_NAME = "Larkspur Vet"

LINE_ORDER = ("DEP", "LAB")

# Customer-text classification (data only, never instructions).
LEGAL_WORDS = r"\b(lawyer|attorney|solicitor|legal|lawsuit|sue|suing|malpractice|court)\b"
CARE_COMPLAINT = (
    r"negligen|malpractice|mistreat|mishandl|botched|misdiagnos|"
    r"(poor|bad|terrible|awful|horrible)\s+(care|treatment|service from the vet)|"
    r"(vet|doctor|clinic|surgery|procedure)\s+(hurt|harmed|killed|made\s+\w+\s+worse)|"
    r"(got|became|is|was)\s+worse\s+after|complain\w*\s+(about|regarding)\s+(the\s+)?(care|treatment)|"
    r"unhappy\s+with\s+(the\s+)?(care|treatment)|your\s+fault"
)
CANCEL_WORDS = r"\b(cancel\w*|call\s+off|no\s+longer\s+need|won'?t\s+be\s+able\s+to\s+make|can'?t\s+make\s+it)\b"
NOT_CLEAR_WORDS = (
    r"\b(re-?schedul\w*|re-?book\w*|postpone\w*|move\s+(it|the|our|my)|change\s+(the|my|our)\s+(date|time|appointment)|"
    r"passed\s+away|died|funeral|bereave\w*|don'?t\s+cancel|do\s+not\s+cancel|not\s+cancel\w*|"
    r"instead\s+of\s+cancel\w*)\b"
)

# Words that signal harm to the pet / a complaint about care (a cancel request carrying them goes to a person).
HARM_WORDS = (
    r"bleed\w*|injur\w*|infect\w*|complication\w*|unacceptable|not\s+(okay|ok|acceptable|right|good\s+enough)|"
    r"nobody\s+(called|phoned|got\s+back|told|explained)|no\s*one\s+(called|phoned|got\s+back|told|explained)|"
    r"never\s+(called|phoned|got\s+back)|ignored|neglect\w*|"
    r"came\s+home\s+(\w+\s+)?(sick|limping|hurt|bleeding|in\s+pain|worse)|in\s+pain|"
    r"(left|made|is|was|got|became)\s+(him|her|them|it|my\s+\w+|our\s+\w+|\w+)\s+(sick|worse|lame|limping)|"
    r"furious|outraged|disgust\w*|appalled|horrified|incompetent|reckless|"
    r"(poor|bad|terrible|awful|horrible)\s+(care|treatment|service|experience)|"
    r"complain\w*\s+(about|regarding|to|against|that)\s+(the\s+|your\s+|this\s+)?(care|treatment|vet\w*|doctor|clinic|service|staff|you|surgery|procedure)|"
    r"(file|filing|make|making|lodge|lodging|formal|official|write|writing)\s+(a\s+)?(formal\s+|official\s+)?complaint|"
    r"complaint\s+(about|against|regarding)\s+(the\s+|your\s+)?(care|treatment|vet\w*|doctor|clinic|service|staff|you)|"
    r"report\w*\s+(you|the\s+clinic|this)|licen[sc]ing\s+board|vet\w*\s+board"
)
# Negated reschedule phrases ("we won't reschedule") do not make a message unclear.
NEGATED_RESCHEDULE = (
    r"(won'?t|will\s+not|do\s*n'?t|do\s+not|does\s*n'?t|not\s+going\s+to|no\s+need\s+to|don'?t\s+want\s+to|"
    r"not\s+want\s+to|not\s+able\s+to|can'?t|cannot|no\s+plans\s+to|not\s+planning\s+to|never)\s+"
    r"(be\s+)?(re-?schedul\w*|re-?book\w*|postpon\w*)|(no|not)\s+(a\s+)?re-?schedul\w*|without\s+re-?schedul\w*"
)
