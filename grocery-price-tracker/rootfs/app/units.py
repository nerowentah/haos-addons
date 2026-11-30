"""Pack sizes ("1L", "12 x 330ml", "2kg", "10 per pack") and unit prices, so different sizes compare fairly."""

from __future__ import annotations

import re
from dataclasses import dataclass

# unit -> (base unit, factor to the base unit)
_UNITS: dict[str, tuple[str, float]] = {
    "kg": ("g", 1000.0),
    "g": ("g", 1.0),
    "gm": ("g", 1.0),
    "gram": ("g", 1.0),
    "grams": ("g", 1.0),
    "mg": ("g", 0.001),
    "l": ("ml", 1000.0),
    "ltr": ("ml", 1000.0),
    "litre": ("ml", 1000.0),
    "liter": ("ml", 1000.0),
    "ml": ("ml", 1.0),
    "cl": ("ml", 10.0),
    "pc": ("pc", 1.0),
    "pcs": ("pc", 1.0),
    "s": ("pc", 1.0),
    "per pack": ("pc", 1.0),
    "pack": ("pc", 1.0),
    "pk": ("pc", 1.0),
    "sheets": ("pc", 1.0),
    "rolls": ("pc", 1.0),
    "biji": ("pc", 1.0),
    "ekor": ("pc", 1.0),
    "tin": ("pc", 1.0),
    "botol": ("pc", 1.0),
    "paket": ("pc", 1.0),
}
_UNIT_ALT = "|".join(sorted((re.escape(u) for u in _UNITS), key=len, reverse=True))
_NUMBER = r"(\d+(?:[.,]\d+)?)"
# "12 x 330ml", "2x1L", "4 X 90g"
_MULTI = re.compile(rf"(\d+)\s*(?:s|pcs|pc|packs?)?\s*[x\u00d7]\s*{_NUMBER}\s*({_UNIT_ALT})\b", re.IGNORECASE)
# "330ml x 12" (weights and volumes only: "24s x 250ml" is the pattern above)
_MEASURE_ALT = "|".join(sorted((re.escape(u) for u, (b, _f) in _UNITS.items() if b != "pc"), key=len, reverse=True))
_MULTI_AFTER = re.compile(rf"{_NUMBER}\s*({_MEASURE_ALT})\s*[x\u00d7]\s*(\d+)\b", re.IGNORECASE)
_SINGLE = re.compile(rf"{_NUMBER}\s*({_UNIT_ALT})\b", re.IGNORECASE)
# per base unit: what a unit price is quoted per
_PER = {"g": (100.0, "100 g"), "ml": (1000.0, "L"), "pc": (1.0, "pc")}


@dataclass(frozen=True, slots=True)
class Size:
    """A pack size in a base unit (g, ml or pc)."""

    amount: float
    unit: str  # g | ml | pc

    @property
    def label(self) -> str:
        if self.unit == "g":
            return f"{self.amount / 1000:g} kg" if self.amount >= 1000 else f"{self.amount:g} g"  # noqa: PLR2004 - 1 kg
        if self.unit == "ml":
            return f"{self.amount / 1000:g} L" if self.amount >= 1000 else f"{self.amount:g} ml"  # noqa: PLR2004 - 1 L
        return f"{self.amount:g} pc"


def _number(text: str) -> float:
    return float(text.replace(",", "."))


def parse_size(text: str) -> Size | None:
    """The pack size named in a title or size field; None when there is none."""

    if not text:
        return None
    match = _MULTI.search(text)
    if match:
        count, amount, unit = int(match.group(1)), _number(match.group(2)), match.group(3).lower()
    else:
        match = _MULTI_AFTER.search(text)
        if match:
            amount, unit, count = _number(match.group(1)), match.group(2).lower(), int(match.group(3))
        else:
            match = _SINGLE.search(text)
            if not match:
                return None
            count, amount, unit = 1, _number(match.group(1)), match.group(2).lower()
    base, factor = _UNITS[unit]
    total = count * amount * factor
    if total <= 0:
        return None
    return Size(round(total, 3), base)


def unit_price(price: float | None, size: Size | None) -> tuple[float, str] | None:
    """(price per 100 g / per L / per piece, its label); None without a price or a size."""

    if price is None or size is None or size.amount <= 0:
        return None
    per, label = _PER[size.unit]
    return round(price * per / size.amount, 4), label


def parse_unit_price_text(text: str) -> tuple[float, str] | None:
    """A vendor's own unit price, e.g. "0.65/pc" or "$1.20 / 100g", when it states one."""

    match = re.search(rf"{_NUMBER}\s*/\s*(\d*)\s*({_UNIT_ALT})\b", text or "", re.IGNORECASE)
    if not match:
        return None
    value = _number(match.group(1))
    quantity = float(match.group(2) or 1)
    base, factor = _UNITS[match.group(3).lower()]
    per, label = _PER[base]
    return round(value * per / (quantity * factor), 4), label
