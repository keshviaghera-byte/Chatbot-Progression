"""`[S1]` citation markers (docs/v2-architecture.md §10.4).

Accepted forms: [S1], [S1][S2], [S1, S2], [S1-S3] (expanded). Markers inside inline code or code blocks
are left alone. Labels that weren't provided are removed from the stored text.
"""

from __future__ import annotations

import re

_CODE = re.compile(r"```.*?```|`[^`\n]*`", re.DOTALL)
_MARKER = re.compile(r"([ \t]*)\[(S\d+(?:\s*(?:,|-|–)\s*S\d+)*)\]")
_LABEL = re.compile(r"S(\d+)")


def _labels(group: str) -> list[str]:
    out: list[str] = []
    for part in re.split(r"\s*,\s*", group):
        bounds = [int(n) for n in _LABEL.findall(part)]
        if (
            len(bounds) == 2
            and re.search(r"[-–]", part)
            and bounds[0] <= bounds[1]
            and bounds[1] - bounds[0] <= 50
        ):
            out.extend(f"S{i}" for i in range(bounds[0], bounds[1] + 1))
        else:
            out.extend(f"S{n}" for n in bounds)
    return out


def _outside_code(text: str):
    """Yield (start, end) spans of text that are not code."""
    pos = 0
    for m in _CODE.finditer(text):
        yield pos, m.start()
        pos = m.end()
    yield pos, len(text)


def cited_labels(text: str) -> list[str]:
    seen: list[str] = []
    for start, end in _outside_code(text):
        for m in _MARKER.finditer(text, start, end):
            for label in _labels(m.group(2)):
                if label not in seen:
                    seen.append(label)
    return seen


def clean_markers(text: str, valid: set[str]) -> str:
    """Keep only labels that were provided; drop markers that become empty."""
    out: list[str] = []
    pos = 0
    for start, end in _outside_code(text):
        out.append(text[pos:start])
        segment = text[start:end]

        def repl(m: re.Match[str]) -> str:
            kept = [lb for lb in _labels(m.group(2)) if lb in valid]
            # A removed marker takes its leading space with it; a kept one keeps it.
            return m.group(1) + "".join(f"[{lb}]" for lb in kept) if kept else ""

        out.append(_MARKER.sub(repl, segment))
        pos = end
    cleaned = "".join(out) + text[pos:]
    return re.sub(r"[ \t]+([.,;:!?])", r"\1", cleaned)


def strip_all_markers(text: str) -> str:
    """For history: each turn numbers its sources from S1 again, so old markers would mislead (G25)."""
    return clean_markers(text, set())
