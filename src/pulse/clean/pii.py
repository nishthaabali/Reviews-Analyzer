"""PII scrub: rules that find personal data in review text and replace it with tokens (§4.2).

``scan_pii(text)`` finds matches and is reused by the final note validator (P6).
``redact(text)`` replaces each match with a token such as ``[PHONE]``. A review that was
changed is flagged ``pii_redacted`` and is never quote-eligible (EC-PII-01..08).

Patterns are shaped so that amounts, years, prices, versions and company names are left alone
(EC-PII-06, EC-PII-07). Overlapping matches are resolved by kind priority, then length.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from pulse.clean.language import ENGLISH_FUNCTION_WORDS

TOKENS = {
    "URL": "[URL]",
    "EMAIL": "[EMAIL]",
    "UPI": "[UPI]",
    "HANDLE": "[HANDLE]",
    "PHONE": "[PHONE]",
    "AADHAAR": "[AADHAAR]",
    "PAN": "[PAN]",
    "ID": "[ID]",
    "NUMBER": "[NUMBER]",
    "NAME": "[NAME]",
}
PRIORITY = {kind: n for n, kind in enumerate(TOKENS)}


@dataclass(frozen=True)
class Match:
    kind: str
    start: int
    end: int
    text: str

    @property
    def token(self) -> str:
        return TOKENS[self.kind]


@dataclass(frozen=True)
class Redaction:
    text: str
    matches: tuple[Match, ...]

    @property
    def redacted(self) -> bool:
        return bool(self.matches)

    def kinds(self) -> set[str]:
        return {m.kind for m in self.matches}


# ---------------------------------------------------------------------------
# Patterns
# ---------------------------------------------------------------------------

_TLDS = r"(?:com|in|co|net|org|io|app|me|ly|gl|xyz|info|link|page|site|online|club|biz|us)"
_URL_END = r"[^\s<>\"'\])}.,!?;:]"
URL_RES = [
    re.compile(rf"(?i)\b(?:https?://|www\.)[^\s<>\"']*{_URL_END}"),
    # Bare domains only when they carry a path (referral / phishing links), so a plain
    # "groww.in" company mention is not treated as PII.
    re.compile(rf"(?i)\b(?:[a-z0-9-]+\.)+{_TLDS}/(?:[^\s<>\"']*{_URL_END})?"),
    re.compile(r"(?i)\b(?:bit\.ly|tinyurl\.com|t\.me|wa\.me|goo\.gl|rb\.gy|cutt\.ly)/\S+"),
]

_PROVIDERS = (
    r"(?:gmail|yahoo|ymail|hotmail|outlook|rediffmail|rediff|icloud|live|protonmail|proton|aol)"
)
_AT = r"(?:@|\s*\(\s*at\s*\)\s*|\s*\[\s*at\s*\]\s*|\s+at\s+)"
_DOT = r"(?:\.|\s*\(\s*dot\s*\)\s*|\s*\[\s*dot\s*\]\s*|\s+dot\s+)"
EMAIL_RES = [
    re.compile(r"(?i)(?<![\w.%+-])[a-z0-9._%+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}\b"),
    # Obfuscated: "name at gmail dot com", "name(at)yahoo(dot)in" (EC-PII-05).
    re.compile(
        rf"(?i)(?<![\w.%+-])[a-z0-9._%+-]+{_AT}{_PROVIDERS}{_DOT}(?:co{_DOT}in|com|in|net)\b"
    ),
    re.compile(
        rf"(?i)(?<![\w.%+-])[a-z0-9._%+-]+\s*[(\[]\s*at\s*[)\]]\s*[a-z0-9-]+{_DOT}[a-z]{{2,}}\b"
    ),
]

# name@bank with no dot-TLD after it: a UPI ID, e.g. "rahul.k@okaxis", "98765xxxxx@ybl".
UPI_RES = [re.compile(r"(?i)(?<![\w.-])[a-z0-9][a-z0-9._-]+@[a-z][a-z0-9]+\b(?!\.[a-z0-9])")]

# @handles. The company's own handles (@groww, @GrowwSupport) are not personal (EC-PII-07).
HANDLE_RES = [
    re.compile(
        r"(?<![\w@.])@(?![Gg]roww?(?:[_.]?[A-Za-z]*)?\b)"
        r"[A-Za-z0-9_](?:[A-Za-z0-9_.]{0,28}[A-Za-z0-9_])"
    )
]

_SEP = r"[\s.-]?"
PHONE_RES = [
    # +91 / 0 prefix optional; 10 digits starting 6-9 with any common grouping.
    re.compile(rf"(?<![\w+])(?:\+?\s?91{_SEP}|0)?[6-9](?:{_SEP}\d){{9}}(?!\d)"),
    # Masked: "98xxxxxx10", "+91 98*******1" (EC-PII-01).
    re.compile(r"(?<![\w+])(?:\+?91[\s-]?)?[6-9][0-9xX*]{9}(?![\w*])"),
]

AADHAAR_RES = [
    re.compile(r"(?<![\d.,])[2-9]\d{3}[\s-]?\d{4}[\s-]?\d{4}(?![\d.,]?\d)"),  # never 0/1 first
    re.compile(r"(?i)(?<!\w)x{4}[\s-]?x{4}[\s-]?\d{4}(?!\d)"),
]

PAN_RES = [re.compile(r"(?i)(?<![a-z0-9])[a-z]{5}\d{4}[a-z](?![a-z0-9])")]

_ID_KEYWORDS = (
    r"order|txn|transaction|trans|ref|reference|utr|rrn|ticket|complaint|case|request|"
    r"application|folio|account|acc|a/c|client|customer|user|demat|dp|ucc|bo|mandate|invoice|crn"
)
_ID_PREFIX_RE = re.compile(
    rf"(?i)\b(?:{_ID_KEYWORDS})\s*(?:id|no\.?|number|num|code|#)?\s*(?:is|:|-|#|=)?\s*$"
)
ID_RES = [
    # "order id 12345678", "ticket no: GRW-23412", "a/c 0012 3456 789" (only the value is kept).
    re.compile(
        rf"(?i)\b(?:{_ID_KEYWORDS})\s*(?:id|no\.?|number|num|code|#)?\s*(?:is|:|-|#|=)?\s*"
        # The value's first token must carry a digit ("since 2019" is not an ID); further
        # space-separated groups must be digits ("0012 3456 789").
        r"(?P<value>(?=[A-Z/-]*\d)[A-Z0-9][A-Z0-9/-]{4,}[A-Z0-9](?:\s\d{2,}){0,3})"
    ),
    # Any long digit run (account numbers, transaction IDs).
    re.compile(r"(?<![\d.,])\d{9,18}(?![\d]|[.,]\d)"),
]

_DIGIT_WORD = r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)"
NUMBER_RES = [
    # Spaced-out digits: "9 8 7 6 5 4 3 2 1 0" (EC-PII-05).
    re.compile(r"(?<![\d.])\d(?:[\s.-]\d){9,}(?![\d.]?\d)"),
    # Spelled-out digits: "nine eight seven six five four ..." (EC-PII-05).
    re.compile(rf"(?i)\b{_DIGIT_WORD}(?:[\s,-]+{_DIGIT_WORD}){{5,}}\b"),
]

# ---- names (EC-PII-03, EC-PII-04) -----------------------------------------------------

# Capitalised words that are not names. Stops "I am Very happy" or "Nobody from support".
_NOT_NAMES = (
    frozenset(
        """
    a an the i im i'm am is are was were be been my me you your we our they he she it this that
    not no yes very so too really just also still only even now then here there today
    happy sad new old good bad worst best great nice satisfied disappointed unable using
    trying facing getting going sure glad sorry fine ok okay thankful grateful frustrated
    angry upset tired regular long senior beginner student retired investor trader user
    customer client member professional working small big first second third last
    groww zerodha upstox angel paytm kite hdfc icici sbi axis kotak nse bse sebi nifty sensex
    google play app apple android ios iphone mutual fund funds stock stocks ipo sip fno gtt mtf
    support team care service help chat bot ai agent executive nobody someone anyone everyone
    nothing response reply call calls email mail message ticket query complaint please kindly
    sir madam mam dear hello hi hey thanks thank team's experience feedback assistance
    behaviour behavior update updates notification notifications sms otp emails people
    guidance advice information info calling contact staff representative advisor
    january february march april may june july august september october november december
    monday tuesday wednesday thursday friday saturday sunday india indian
    """.split()
    )
    | ENGLISH_FUNCTION_WORDS
)

# Common Indian first names and surnames (unambiguous ones: "Ram", "Dev", "Asha", "Sunny" and
# the like are left out because they are also ordinary words).
_FIRST_NAMES = frozenset(
    """
    aarav aditi aditya ajay akash akshay alok aman amit amita anand anil anita anjali ankit
    ankita anuj anupam arjun arun aruna ashish ashok avinash ayush deepak deepika dinesh divya
    gaurav geeta gopal harish hemant isha jatin jyoti kajal kamal kavita kavya kunal
    lakshmi lalit madhuri mahesh manish manoj meena meera mohan mohit mukesh nandini naresh
    naveen neeraj neha nikhil nisha nitin pankaj pooja prakash pranav prashant pratik
    preeti priya priyanka rahul rajat rajesh rajiv rakesh ramesh ravi ritu rohan rohit
    sachin sahil sakshi sandeep sanjay santosh sapna sarita satish shalini shivam shreya
    shruti shubham simran sneha sonia sudhir sumit sunil sunita suresh swati tanvi tarun
    tushar uday varun vijay vikas vikram vinay vinod vishal vivek yash yogesh janvi
    """.split()
)
_SURNAMES = frozenset(
    """
    sharma verma gupta singh kumar kumari patel shah mehta joshi mishra pandey yadav chauhan
    reddy rao iyer iyengar nair menon pillai das dutta ghosh bose banerjee chatterjee
    mukherjee agarwal aggarwal jain bansal goel mittal saxena srivastava tiwari tripathi
    dubey chaudhary choudhary thakur rathore malhotra kapoor khanna arora bhatia sethi
    desai kulkarni deshpande patil pawar shinde jadhav naidu shetty hegde
    """.split()
)

_CAP = r"[A-Z][a-z]{1,20}"
_ANY = r"[A-Za-z][a-z]{1,20}"
NAME_CUE_RES = [
    # "my name is rahul", "myself Rahul Sharma"
    re.compile(rf"(?i:\bmy\s+name\s+is|\bmy\s+name's|\bmyself)\s+(?P<value>{_ANY}(?:\s+{_CAP})?)"),
    # "Mr. Sharma", "Smt Kavita"
    re.compile(rf"(?i:\b(?:mr|mrs|ms|miss|shri|smt|sri|dr)\.?)\s+(?P<value>{_ANY}(?:\s+{_CAP})?)"),
    # "agent named Priya", "executive called rohit"
    re.compile(
        r"(?i:\b(?:agent|executive|representative|advisor|associate|person|guy|lady|rm|"
        r"officer|staff|employee)\s+(?:named|called|name)\s+)"
        rf"(?P<value>{_ANY}(?:\s+{_CAP})?)"
    ),
    # "Priya from support", "Rohit from Groww customer care"
    re.compile(
        rf"(?P<value>{_CAP}(?:\s+{_CAP})?)\s+(?i:from|of)\s+(?i:the\s+)?(?i:groww\s+)?"
        r"(?i:customer\s+)?(?i:support|care|service|team|helpdesk|help\s*desk|chat)"
    ),
    # "executive Priya was rude", "agent Rohit"
    re.compile(
        r"(?i:\b(?:agent|executive|representative|advisor|associate|rm)\s+)"
        rf"(?P<value>{_CAP}(?:\s+{_CAP})?)"
    ),
    # "I am Rahul", "I'm Rahul Sharma"
    re.compile(rf"(?i:\bi\s*am|\bi'm|\bim)\s+(?P<value>{_ANY}(?:\s+{_CAP})?)"),
]
_WORD_RE = re.compile(r"\b[A-Za-z][a-z]{1,20}\b")


def _is_currency_amount(text: str, start: int, end: int) -> bool:
    before = text[max(0, start - 5) : start].lower()
    after = text[end : end + 8].lower()
    return bool(
        re.search(r"(₹|rs\.?|inr|\$|usd)\s*$", before)
        or re.match(r"\s*(₹|rs\b|rupees|inr|/-|lakh|crore|shares|units)", after)
    )


def _name_ok(value: str, cue_index: int) -> bool:
    """Decide whether a name-cue capture really is a name."""
    words = value.split()
    first = words[0].lower()
    if first in _NOT_NAMES:
        return False
    if cue_index in (0, 1, 2):  # explicit cues: "my name is", "Mr.", "agent named"
        return True
    if first in _FIRST_NAMES or any(w.lower() in _SURNAMES for w in words):
        return True
    if cue_index == 5:  # "I am X": only known first names or surnames (checked above)
        return False
    return value[0].isupper()  # "Priya from support", "agent Priya"


def _trim_name(value: str) -> str:
    """Drop a trailing word that is clearly not part of the name ("Rahul Very ...")."""
    words = value.split()
    while len(words) > 1 and words[-1].lower() in _NOT_NAMES:
        words.pop()
    return " ".join(words)


def _iter_regex(
    kind: str,
    patterns: Iterable[re.Pattern[str]],
    text: str,
    keep: Callable[[re.Match[str]], bool] | None = None,
) -> Iterable[Match]:
    for pattern in patterns:
        for m in pattern.finditer(text):
            group = "value" if "value" in pattern.groupindex and m.group("value") else 0
            start, end = m.span(group)
            if keep and not keep(m):
                continue
            yield Match(kind, start, end, text[start:end])


def _names(text: str) -> Iterable[Match]:
    for i, pattern in enumerate(NAME_CUE_RES):
        for m in pattern.finditer(text):
            value = _trim_name(m.group("value"))
            if not _name_ok(value, i):
                continue
            start = m.start("value")
            yield Match("NAME", start, start + len(value), value)
    # "Rahul Sharma", "Priya" (known first names, capitalised) and "... Sharma" surnames.
    for m in _WORD_RE.finditer(text):
        word = m.group(0)
        low = word.lower()
        if word[0].isupper() and (low in _FIRST_NAMES or low in _SURNAMES):
            start, end = m.span()
            nxt = re.match(rf"\s+({_CAP})\b", text[end:])
            if (
                nxt
                and (low in _FIRST_NAMES or nxt.group(1).lower() in _SURNAMES)
                and nxt.group(1).lower() not in _NOT_NAMES
            ):
                end += nxt.end()  # "Rahul Sharma", "Akash Gaikwad"
            if low in _SURNAMES:
                prev = re.search(rf"({_CAP})\s+$", text[:start])
                if prev and prev.group(1).lower() not in _NOT_NAMES:
                    start = prev.start(1)  # "Nishant Kumar"
            yield Match("NAME", start, end, text[start:end])


def scan_pii(text: str, *, names: bool = True) -> list[Match]:
    """All PII matches in ``text``, non-overlapping, in text order."""
    if not text:
        return []
    candidates: list[Match] = [
        *_iter_regex("URL", URL_RES, text),
        *_iter_regex("EMAIL", EMAIL_RES, text),
        *_iter_regex("UPI", UPI_RES, text),
        *_iter_regex("HANDLE", HANDLE_RES, text),
        *_iter_regex("PHONE", PHONE_RES, text, keep=lambda m: _phone_ok(m, text)),
        *_iter_regex("AADHAAR", AADHAAR_RES, text, keep=lambda m: _aadhaar_ok(m, text)),
        *_iter_regex("PAN", PAN_RES, text),
        *_iter_regex("ID", ID_RES, text, keep=lambda m: _id_ok(m, text)),
        *_iter_regex("NUMBER", NUMBER_RES, text),
    ]
    if names:
        candidates.extend(_names(text))
    candidates.sort(key=lambda c: (PRIORITY[c.kind], -(c.end - c.start), c.start))
    chosen: list[Match] = []
    for cand in candidates:
        if all(cand.end <= c.start or cand.start >= c.end for c in chosen):
            chosen.append(cand)
    return sorted(chosen, key=lambda c: c.start)


def _phone_ok(m: re.Match[str], text: str) -> bool:
    value = m.group(0)
    if _is_currency_amount(text, *m.span()):
        return False
    if any(ch in value for ch in "xX*"):  # masked form needs a real mask, not one stray x
        return sum(ch in "xX*" for ch in value) >= 3 and sum(ch.isdigit() for ch in value) >= 2
    return True


def _aadhaar_ok(m: re.Match[str], text: str) -> bool:
    groups = re.findall(r"\d{4}", m.group(0))
    if len(groups) == 3 and all(re.fullmatch(r"(19|20)\d\d", g) for g in groups):
        return False  # "2024 2025 2026" is a list of years
    if _ID_PREFIX_RE.search(text[: m.start()]):
        return False  # "UTR 412345678901": same shape, but labelled by its keyword as an ID
    return not _is_currency_amount(text, *m.span())


def _id_ok(m: re.Match[str], text: str) -> bool:
    has_value = "value" in m.re.groupindex and m.group("value")
    value = m.group("value") if has_value else m.group(0)
    start, end = m.span("value") if has_value else m.span()
    if _is_currency_amount(text, start, end):
        return False
    digits = sum(ch.isdigit() for ch in value)
    return digits >= 4 if has_value else True


def redact(text: str, *, names: bool = True) -> Redaction:
    """Replace every PII match with its token. Re-scans until clean (at most 3 passes)."""
    all_matches: list[Match] = []
    for _ in range(3):
        matches = scan_pii(text, names=names)
        if not matches:
            break
        all_matches.extend(matches)
        for m in reversed(matches):
            text = text[: m.start] + m.token + text[m.end :]
    return Redaction(text=text, matches=tuple(all_matches))
