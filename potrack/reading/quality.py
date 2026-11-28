"""Is this text real, or garbage that only looks like text? Two tests, both must pass.

1. Characters: at least 85% of the non-space characters are ordinary ones (A-Z, a-z, 0-9, ₹ and
   everyday punctuation). Sample 4's text layer scores about 25%: it is mostly symbols like ¶ ± ¿.
2. Structure: the parser must find at least two PO landmarks (PO-number label, date label, vendor
   label, total label, line-item table header). This catches text made of ordinary letters that is
   still scrambled, or a document that is not a PO at all.

Counting characters alone is not enough; sample 4 has hundreds of them.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .po_parser import ParsedPO

_ORDINARY = re.compile(r"[A-Za-z0-9₹.,:;\-–/()#&%@'\"+*_=|\[\]]")
MIN_CHARS = 25
MIN_ORDINARY_SHARE = 0.85
MIN_LANDMARKS = 2


@dataclass
class Quality:
    readable: bool
    reason: str | None
    char_count: int
    ordinary_share: float
    landmarks: int

    def as_dict(self) -> dict:
        return {
            "readable": self.readable, "reason": self.reason, "char_count": self.char_count,
            "ordinary_share": round(self.ordinary_share, 3), "landmarks": self.landmarks,
        }


def assess(text: str, parsed: ParsedPO) -> Quality:
    chars = [c for c in text if not c.isspace()]
    count = len(chars)
    share = sum(1 for c in chars if _ORDINARY.match(c)) / count if count else 0.0
    landmarks = parsed.structure_score

    reason = None
    if count < MIN_CHARS:
        reason = "it has no usable text layer (it is probably a scanned image)"
    elif share < MIN_ORDINARY_SHARE:
        reason = f"its text layer is garbled (only {share:.0%} of the characters are normal letters, digits or punctuation)"
    elif landmarks < MIN_LANDMARKS:
        reason = "its text doesn't look like a purchase order (no PO number, date, total or item table labels found)"
    return Quality(reason is None, reason, count, share, landmarks)
