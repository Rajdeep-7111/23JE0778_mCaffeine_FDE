"""A common shape for text from either source (PDF text layer or OCR), and grouping it into rows.

Everything downstream (quality test, parser) works on `Row`s, so both sources share one parser.
Coordinates are PDF points (1/72 inch) from the top-left of the page.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Word:
    text: str
    x0: float
    x1: float
    top: float
    bottom: float
    page: int = 1
    conf: float | None = None  # OCR confidence 0-100; None for the text layer

    @property
    def mid_y(self) -> float:
        return (self.top + self.bottom) / 2

    @property
    def height(self) -> float:
        return max(self.bottom - self.top, 1.0)


@dataclass
class Chunk:
    """Words on one row that sit close together: a label, a value, or one table cell."""
    words: list[Word]

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def x0(self) -> float:
        return self.words[0].x0

    @property
    def x1(self) -> float:
        return self.words[-1].x1

    @property
    def min_conf(self) -> float | None:
        confs = [w.conf for w in self.words if w.conf is not None]
        return min(confs) if confs else None


@dataclass
class Row:
    page: int
    top: float
    bottom: float
    chunks: list[Chunk] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "  ".join(c.text for c in self.chunks)


def build_rows(words: list[Word], gap_factor: float = 0.9) -> list[Row]:
    """Group words into visual rows, then split each row into chunks wherever there is a wide gap.

    A word joins a row when its vertical middle falls inside the row's band. A new chunk starts
    when the horizontal gap is wider than ~0.9 x the text height (a normal space is ~0.25 x).
    """
    rows: list[Row] = []
    pending: list[list[Word]] = []
    for w in sorted(words, key=lambda w: (w.page, w.mid_y, w.x0)):
        if pending:
            band = pending[-1]
            ref = band[0]
            same_page = ref.page == w.page
            top = min(x.top for x in band)
            bottom = max(x.bottom for x in band)
            slack = 0.25 * ref.height
            if same_page and top - slack <= w.mid_y <= bottom + slack:
                band.append(w)
                continue
        pending.append([w])

    for band in pending:
        band.sort(key=lambda w: w.x0)
        height = sorted(w.height for w in band)[len(band) // 2]
        chunks: list[Chunk] = [Chunk([band[0]])]
        for w in band[1:]:
            if w.x0 - chunks[-1].x1 > gap_factor * height:
                chunks.append(Chunk([w]))
            else:
                chunks[-1].words.append(w)
        rows.append(Row(page=band[0].page, top=min(w.top for w in band),
                        bottom=max(w.bottom for w in band), chunks=chunks))
    return rows
