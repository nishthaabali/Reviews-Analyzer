"""Build eval dataset D1: synthetic PII corpus (eval.md §3, P2 metrics).

Every value is synthetic (random digits, made-up handles); no real reviewer data is used.
Output: ``evals/datasets/D1_pii.jsonl``, one case per line::

    {"id": "pos-001", "text": "...", "spans": [{"start": 10, "end": 20, "kind": "PHONE"}]}

Negatives have ``"spans": []`` and carry hard negatives (amounts, years, prices, versions,
broker and bank names). Re-run with ``python evals/build_d1.py``; the seed keeps it stable.
"""

from __future__ import annotations

import json
import random
import string
from collections.abc import Callable
from pathlib import Path

OUT = Path(__file__).parent / "datasets" / "D1_pii.jsonl"
rng = random.Random(20261128)

FIRST = ["Rahul", "Priya", "Amit", "Neha", "Rohit", "Sneha", "Vikram", "Pooja", "Arjun", "Kavya"]
OTHER_FIRST = ["Tanvir", "Gurpreet", "Faizan", "Harsimran", "Lalremruata", "Wasim", "Bhavesh"]
LAST = ["Sharma", "Verma", "Gupta", "Patel", "Reddy", "Nair", "Iyer", "Joshi", "Mehta", "Das"]
BANKS = ["okaxis", "oksbi", "okhdfcbank", "okicici", "ybl", "paytm", "ibl", "upi", "axl"]
PROVIDERS = ["gmail", "yahoo", "outlook", "hotmail", "rediffmail"]


def digits(n: int) -> str:
    return "".join(rng.choice(string.digits) for _ in range(n))


def mobile() -> str:
    return rng.choice("6789") + digits(9)


def gen_phone() -> str:
    m = mobile()
    return rng.choice(
        [
            m,
            f"+91 {m[:5]} {m[5:]}",
            f"+91-{m}",
            f"0{m}",
            f"{m[:3]}-{m[3:6]}-{m[6:]}",
            f"91{m}",
            " ".join(m),
        ]
    )


def gen_masked_phone() -> str:
    m = mobile()
    return m[:2] + rng.choice(["x", "X", "*"]) * 6 + m[-2:]


def gen_email() -> str:
    f, last = rng.choice(FIRST).lower(), rng.choice(LAST).lower()
    return rng.choice([f"{f}.{last}{digits(2)}", f"{f}{digits(3)}", f"{f}_{last}"]) + (
        f"@{rng.choice(PROVIDERS)}.{rng.choice(['com', 'in', 'co.in'])}"
    )


def gen_obf_email() -> str:
    f = rng.choice(FIRST).lower() + digits(2)
    p = rng.choice(PROVIDERS)
    return rng.choice([f"{f} at {p} dot com", f"{f}(at){p}(dot)com", f"{f} [at] {p} [dot] in"])


def gen_upi() -> str:
    return rng.choice([rng.choice(FIRST).lower() + digits(2), mobile()]) + "@" + rng.choice(BANKS)


def gen_pan() -> str:
    pan = "".join(rng.choice(string.ascii_uppercase) for _ in range(5)) + digits(4)
    pan += rng.choice(string.ascii_uppercase)
    return pan if rng.random() > 0.2 else pan.lower()


def gen_aadhaar() -> str:
    a = rng.choice("23456789") + digits(11)
    return rng.choice(
        [a, f"{a[:4]} {a[4:8]} {a[8:]}", f"{a[:4]}-{a[4:8]}-{a[8:]}", f"XXXX XXXX {a[8:]}"]
    )


def gen_url() -> str:
    code = "".join(rng.choice(string.ascii_letters + string.digits) for _ in range(6))
    return rng.choice(
        [
            f"https://bit.ly/{code}",
            f"http://groww-kyc-{code.lower()}.com/login",
            f"www.free-tips-{code.lower()}.in",
            f"groww.app.link/{code}",
            f"t.me/{code}",
        ]
    )


def gen_handle() -> str:
    return (
        "@"
        + rng.choice(FIRST).lower()
        + rng.choice(["_", ".", ""])
        + rng.choice(["trader", "invests", digits(3)])
    )


def gen_spelled() -> str:
    words = "zero one two three four five six seven eight nine".split()
    return " ".join(words[int(d)] for d in mobile())


# (kind, generator, templates). "{}" marks where the PII value goes.
POSITIVE_SPECS: list[tuple[str, Callable[[], str], list[str]]] = [
    (
        "PHONE",
        gen_phone,
        [
            "Withdrawal pending for 6 days, call me on {} please",
            "Support never called back on my number {} even after 3 tickets",
            "My registered mobile {} is not getting the OTP",
            "Please contact {} regarding the failed SIP debit",
        ],
    ),
    ("PHONE", gen_masked_phone, ["They called from {} and asked for my OTP, beware"]),
    (
        "EMAIL",
        gen_email,
        [
            "I mailed {} twice about the IPO refund, no reply",
            "My account email {} was changed without consent",
            "Send the statement to {} as I cannot download it",
        ],
    ),
    ("EMAIL", gen_obf_email, ["Reach me at {} for proof of the glitch"]),
    (
        "UPI",
        gen_upi,
        [
            "Money debited from {} but the order failed",
            "Mandate set up on {} keeps getting rejected",
        ],
    ),
    (
        "PAN",
        gen_pan,
        [
            "KYC rejected even though my PAN {} is valid",
            "PAN {} shows already linked to another account",
        ],
    ),
    (
        "AADHAAR",
        gen_aadhaar,
        [
            "Aadhaar {} verification keeps failing during KYC",
            "uploaded aadhar {} three times still pending",
        ],
    ),
    (
        "URL",
        gen_url,
        [
            "Got a fake message with link {} asking for KYC update",
            "This referral {} gives free shares, try it",
        ],
    ),
    ("HANDLE", gen_handle, ["Follow {} on Telegram for tips, better than this app"]),
    (
        "ID",
        lambda: digits(rng.choice([9, 11, 13, 16])),
        [
            "Order id {} is stuck in pending since Monday",
            "Transaction ID {} shows success but no units allotted",
            "My account number {} is frozen without reason",
        ],
    ),
    (
        "ID",
        lambda: rng.choice(["GRW", "TKT", "CS"]) + "-" + digits(rng.choice([5, 6, 8])),
        ["Ticket no: {} has been open for two weeks"],
    ),
    ("NUMBER", gen_spelled, ["my number is {} call after six"]),
]

NAME_TEMPLATES = [
    ("My name is {} and my withdrawal is stuck", lambda: f"{rng.choice(FIRST)} {rng.choice(LAST)}"),
    ("my name is {}, please refund my money", lambda: rng.choice(OTHER_FIRST).lower()),
    ("Myself {}, using Groww since 2021", lambda: f"{rng.choice(FIRST)} {rng.choice(LAST)}"),
    ("I am {}, a long term investor here", lambda: rng.choice(FIRST)),
    ("{} from support was very rude on the call", lambda: rng.choice(FIRST + OTHER_FIRST)),
    ("{} from customer care closed my ticket", lambda: rng.choice(OTHER_FIRST)),
    ("The executive {} promised a callback that never came", lambda: rng.choice(FIRST)),
    ("An agent named {} helped me fix the KYC", lambda: rng.choice(OTHER_FIRST)),
    ("Mr. {} from the branch was helpful", lambda: rng.choice(LAST)),
    (
        "Thanks {} for resolving the mandate issue quickly",
        lambda: f"{rng.choice(FIRST)} {rng.choice(LAST)}",
    ),
]

NEGATIVES = [
    "Lost ₹{a} in F&O within 2 days",
    "Withdrawal of Rs {a} took 5 days to reach my bank",
    "Bought {s} shares at {p} and the app froze",
    "NIFTY 50 crossed 24000 and the app crashed",
    "Version 8.{v}.1 keeps crashing on Android 14",
    "SIP of ₹{a} per month since 2019, happy so far",
    "Brokerage is ₹20 per order, higher than Zerodha",
    "HDFC, SBI and ICICI bank linking works fine",
    "T+1 settlement but money comes after 3 days",
    "Returns of 12.5% in 2024 on my mutual funds",
    "Market opens at 9:15 am but app loads at 9:30",
    "IPO of {s} crore was oversubscribed 40 times",
    "Charges went up between 2024 2025 2026 every year",
    "I am very happy with the new update",
    "I am facing login issues since the last update",
    "Response from support was slow but polite",
    "Experience from customer care was disappointing",
    "Groww is better than Upstox and Angel One",
    "Order of {a} rupees failed twice yesterday",
    "Account opening took 3 days only",
    "Using this application since 2020 without problems",
    "Opened a SIP account in 2023 and it works",
    "Please tag @groww so they fix the chart lag",
    "Called the toll free 1800 123 4567 number",
    "Lost 1,00,000 in options because of lag",
    "Pledge margin of 50% is too low on NSE stocks",
    "Price moved from 2,345.60 to 2,410.25 before my order",
    "24x7 support is not true at all",
    "groww.in website is faster than the app",
    "Rs.{a}/- debited twice for one order",
    "Paid ₹{a} for MTF interest in 30 days",
    "Q2 2026 results page shows wrong EPS",
    "Kotak and Axis UPI both work for deposits",
    "Only 4.5 stars because charts lag at 3:29 pm",
    "Holding 1200 units of the index fund since 2022",
    "Got 5 lots in the IPO allotment, thank you",
]


def build() -> list[dict]:
    cases: list[dict] = []
    n = 0
    while len(cases) < 160:
        for kind, gen, templates in POSITIVE_SPECS:
            template = rng.choice(templates)
            value = gen()
            start = template.index("{}")
            text = template.replace("{}", value, 1)
            n += 1
            cases.append(
                {
                    "id": f"pos-{n:03d}",
                    "text": text,
                    "spans": [{"start": start, "end": start + len(value), "kind": kind}],
                }
            )
    for template, gen in NAME_TEMPLATES * 3:
        value = gen()
        start = template.index("{}")
        n += 1
        cases.append(
            {
                "id": f"pos-{n:03d}",
                "text": template.replace("{}", value, 1),
                "spans": [{"start": start, "end": start + len(value), "kind": "NAME"}],
            }
        )
    m = 0
    while m < 150:
        for template in NEGATIVES:
            text = template.format(
                a=rng.choice(["500", "10000", "25,000", "1,50,000", "99999", "2500"]),
                s=rng.choice(["10", "50", "500", "1200"]),
                p=rng.choice(["2,345.60", "187.45", "3,010"]),
                v=rng.randint(10, 99),
            )
            m += 1
            cases.append({"id": f"neg-{m:03d}", "text": text, "spans": []})
            if m >= 150:
                break
    return cases


if __name__ == "__main__":
    OUT.parent.mkdir(parents=True, exist_ok=True)
    rows = build()
    OUT.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), "utf-8")
    pos = sum(1 for r in rows if r["spans"])
    print(f"wrote {len(rows)} cases ({pos} positive, {len(rows) - pos} negative) to {OUT}")
