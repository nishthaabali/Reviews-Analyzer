"""Table-driven PII rules: one block of positives and negatives per pattern (EC-PII-01..08)."""

from __future__ import annotations

import pytest

from pulse.clean.pii import redact, scan_pii

POSITIVES = [
    # (kind, text, the exact span that must be redacted)
    ("EMAIL", "mail me at rahul.k99@gmail.com please", "rahul.k99@gmail.com"),
    ("EMAIL", "write to priya at gmail dot com today", "priya at gmail dot com"),
    ("EMAIL", "id is test12(at)yahoo(dot)in ok", "test12(at)yahoo(dot)in"),
    ("URL", "scam link https://bit.ly/3xYz9 avoid", "https://bit.ly/3xYz9"),
    ("URL", "see www.fake-groww.com/kyc now", "www.fake-groww.com/kyc"),
    ("URL", "referral groww.app.link/AB12cd here", "groww.app.link/AB12cd"),
    ("HANDLE", "follow @trader_ravi for tips", "@trader_ravi"),
    ("UPI", "paid to ravi.k@okaxis but failed", "ravi.k@okaxis"),
    ("UPI", "my upi 9876543210@ybl got debited", "9876543210@ybl"),
    ("PHONE", "call me on 9876543210 asap", "9876543210"),
    ("PHONE", "my number +91 98765 43210", "+91 98765 43210"),
    ("PHONE", "reach me +91-7012345678 anytime", "+91-7012345678"),
    ("PHONE", "landline 08123456789 works", "08123456789"),
    ("PHONE", "masked 98xxxxxx10 number", "98xxxxxx10"),
    ("PHONE", "spaced 9 8 7 6 5 4 3 2 1 0 here", "9 8 7 6 5 4 3 2 1 0"),
    ("PAN", "my PAN ABCDE1234F is linked", "ABCDE1234F"),
    ("PAN", "pan abcde1234f lowercase", "abcde1234f"),
    ("AADHAAR", "aadhaar 2345 6789 0123 uploaded", "2345 6789 0123"),
    ("AADHAAR", "aadhar 234567890123 rejected", "234567890123"),
    ("AADHAAR", "masked XXXX XXXX 4321 shown", "XXXX XXXX 4321"),
    ("ID", "order id 1234567890123 stuck", "1234567890123"),
    ("ID", "ticket no: GRW-23412 pending", "GRW-23412"),
    ("ID", "Ticket number is 12345678", "12345678"),
    ("ID", "account 001234567890 frozen", "001234567890"),
    ("ID", "UTR 412345678901 shows success", "412345678901"),
    (
        "NUMBER",
        "nine eight seven six five four three two",
        "nine eight seven six five four three two",
    ),
    ("NAME", "My name is Rahul Sharma and my funds are stuck", "Rahul Sharma"),
    ("NAME", "my name is tanvir, please help", "tanvir"),
    ("NAME", "I am Rahul, using the app daily", "Rahul"),
    ("NAME", "Priya from support was rude", "Priya"),
    ("NAME", "Gurpreet from customer care hung up", "Gurpreet"),
    ("NAME", "executive Rohit closed my ticket", "Rohit"),
    ("NAME", "agent named simran was helpful", "simran"),
    ("NAME", "Mr. Verma promised a callback", "Verma"),
    ("NAME", "Nishant Kumar from the team", "Nishant Kumar"),
    ("NAME", "Akash Gaikwad here, app is great", "Akash Gaikwad"),
]

NEGATIVES = [
    "lost ₹10000 in 2024 on F&O",
    "Rs 1,00,000 withdrawal took 5 days",
    "version 8.91.1 keeps crashing",
    "NIFTY 50 crossed 24000 today",
    "HDFC, SBI, ICICI and Kotak all work with NSE and BSE",
    "bought 500 shares at 2,345.60 each",
    "24x7 support is a lie",
    "between 2024 2025 2026 charges rose",
    "groww.in is better than zerodha.com",
    "₹ 9876543210 crore market cap",
    "SIP of 5000 per month since 2019",
    "T+1 settlement and 1.5% returns",
    "I am very happy with Groww",
    "I am facing issues since the update",
    "I'm Expecting Import External Portfolio Option",
    "Response from support was slow",
    "Experience from customer care was bad",
    "order of 10000 rupees failed",
    "Account opening took 3 days",
    "I have been using this application since 2019",
    "opened a SIP account in 2023 and it works",
    "market opens at 9:15 am and closes 3:30 pm",
    "IPO of 1200 crore oversubscribed 45 times",
    "please tag @groww and @GrowwSupport to fix",
    "call the toll free 1800 123 4567 number",
    "Groww Zerodha Upstox Angel One Dhan comparison",
]


@pytest.mark.parametrize(
    "kind, text, span", POSITIVES, ids=[f"{k}:{t[:25]}" for k, t, _ in POSITIVES]
)
def test_positive(kind: str, text: str, span: str) -> None:
    matches = scan_pii(text)
    assert any(m.kind == kind and m.text == span for m in matches), matches
    red = redact(text)
    assert red.redacted and span not in red.text and f"[{kind}]" in red.text
    assert scan_pii(red.text) == []  # a redacted text is clean


@pytest.mark.parametrize("text", NEGATIVES)
def test_negative(text: str) -> None:
    assert scan_pii(text) == []
    assert redact(text).text == text


def test_names_can_be_turned_off() -> None:
    assert scan_pii("Priya from support was rude", names=False) == []
    assert scan_pii("call 9876543210", names=False)


def test_multiple_kinds_in_one_review() -> None:
    red = redact("I am Rahul, call 9876543210 or mail rahul@gmail.com, PAN ABCDE1234F")
    assert red.text == "I am [NAME], call [PHONE] or mail [EMAIL], PAN [PAN]"
    assert red.kinds() == {"NAME", "PHONE", "EMAIL", "PAN"}
