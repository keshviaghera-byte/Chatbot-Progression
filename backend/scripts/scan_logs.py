"""Scan application logs for things that must never be logged (V6 step 5, roadmap §38, docs/v6-security.md).

Reads log text from files or stdin (e.g. `docker compose logs api | python scripts/scan_logs.py -`) and
reports every line that contains:

- an API key or bearer token (Groq keys start with `gsk_`);
- a session cookie or `set-cookie` header;
- a payment card number (13–19 digits passing the Luhn check);
- an Indian phone number, an Aadhaar-like 12-digit number;
- an e-mail address (allowed only for the fixed test/admin addresses given with --allow-email);
- a password field;
- chat message content (a JSON log field named content/text/message_text/answer).

Exit code 1 when anything is found. It prints the rule and a masked excerpt, never the full secret.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

RULES: dict[str, re.Pattern[str]] = {
    "api_key": re.compile(r"\bgsk_[A-Za-z0-9]{16,}"),
    "bearer_token": re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{16,}"),
    "cookie": re.compile(r"(?i)(set-cookie|\bsession=)[^;\s\"]{8,}"),
    "password_field": re.compile(r"(?i)\"password\"\s*:\s*\"[^\"]+\""),
    "phone_in": re.compile(r"(?<!\d)(?:\+91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)"),
    "aadhaar_like": re.compile(r"(?<!\d)\d{4}\s\d{4}\s\d{4}(?!\d)"),
    "email": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
}
CARD = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
CONTENT_FIELDS = {"content", "text", "message_text", "answer", "question", "prompt"}
# Timestamps, ids and durations look like numbers: ignore digit runs inside these keys.
NUMERIC_KEYS = {"timestamp", "request_id", "duration_ms", "latency_ms", "ttft_ms"}


def luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


def mask(s: str) -> str:
    return s[:4] + "…" + s[-2:] if len(s) > 8 else "…"


def scan_line(
    line: str, allow_emails: set[str], allow_domains: tuple[str, ...] = ()
) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    text = line
    try:
        start = line.index("{")
        entry = json.loads(line[start:])
        if isinstance(entry, dict):
            for key in CONTENT_FIELDS & set(entry):
                if isinstance(entry[key], str) and entry[key].strip():
                    found.append(("content_field", f"{key}={mask(entry[key])}"))
            text = json.dumps({k: v for k, v in entry.items() if k not in NUMERIC_KEYS})
    except ValueError:
        pass
    for name, rule in RULES.items():
        for m in rule.finditer(text):
            value = m.group(0)
            if name == "email" and (
                value.lower() in allow_emails or (allow_domains and value.lower().endswith(allow_domains))
            ):
                continue
            found.append((name, mask(value)))
    for m in CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and luhn(digits) and len(set(digits)) > 1:
            found.append(("card_number", mask(digits)))
    return found


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("files", nargs="+", help="log files, or - for stdin")
    p.add_argument(
        "--allow-email", action="append", default=[], help="an address that may appear (repeatable)"
    )
    p.add_argument(
        "--allow-email-domain", action="append", default=[], help="e.g. example.com (test accounts)"
    )
    args = p.parse_args()
    allow = {e.lower() for e in args.allow_email}
    domains = tuple("@" + d.lower() for d in args.allow_email_domain)
    counts: Counter[str] = Counter()
    lines = 0
    for name in args.files:
        stream = sys.stdin if name == "-" else Path(name).open(encoding="utf-8", errors="replace")
        for n, line in enumerate(stream, start=1):
            lines += 1
            for rule, excerpt in scan_line(line, allow, domains):
                counts[rule] += 1
                if counts[rule] <= 5:
                    print(f"{name}:{n}: {rule}: {excerpt}")
    print(f"scanned {lines} lines: " + (", ".join(f"{k} {v}" for k, v in counts.items()) or "nothing found"))
    return 1 if counts else 0


if __name__ == "__main__":
    sys.exit(main())
