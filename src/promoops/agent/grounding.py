"""Grounding check for final answers (spec 3, FR-3-10). Pure.

Every figure in the answer should come from somewhere we trust: a structured tool result, the question
or the business date. Figures present *only* in untrusted free text (catalog descriptions, ERP status
text, carrier event text) do not count, so a price planted by a prompt injection is flagged.

This is a heuristic signal for reviewers, not a proof of correctness: paraphrased or derived figures
("about two thousand", a sum the model computed) are flagged or missed. Business figures that matter are
computed in code (the quote workflow), never by the model.
"""

import re
from collections.abc import Iterable, Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

# Keys whose string values are untrusted free text (MCP contracts mark them UNTRUSTED).
UNTRUSTED_KEYS = frozenset(
    {"description", "product_description", "erp_status_text", "erp_explanation", "location"}
)
# Integers this small are counts ("3 warehouses", "1 colour") and too common to be meaningful.
SMALL_INTEGER_LIMIT = 12

_FIGURE = re.compile(r"(?<![\w.])\$?\s?(?:(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?|(\.\d+))(?![\w])")
# Strings count as trusted evidence only when they are structured scalars (decimal amounts, ISO dates and
# times, upper-case codes such as PO-10245) or deterministic text our own code writes. Free text from
# upstream systems (names, filenames, notes) can carry planted figures (review R3-06).
_STRUCTURED = re.compile(
    r"^(?:-?\d+(?:\.\d+)?"  # decimal amount
    r"|\d{4}-\d{2}-\d{2}(?:[T ][0-9:.]+(?:Z|[+-]\d{2}:?\d{2})?)?"  # ISO date / datetime
    r"|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"  # UUID (quote IDs)
    r"|[A-Z0-9]+(?:-[A-Z0-9]+)*)$"  # upper-case code
)
OWN_TEXT_KEYS = frozenset({"assumptions"})


def _iter_figures(text: str) -> list[Decimal]:
    """Numeric figures in order of appearance, normalised: '$10,812.00' -> 10812, '0.250' -> 0.25."""
    out = []
    for match in _FIGURE.finditer(text):
        raw = (
            "0" + match.group(3)
            if match.group(3)
            else match.group(1).replace(",", "") + (match.group(2) or "")
        )
        try:
            out.append(Decimal(raw).normalize())
        except InvalidOperation:  # pragma: no cover - the regex only admits digits
            continue
    return out


def extract_figures(text: str) -> set[Decimal]:
    return set(_iter_figures(text))


def _walk(value: Any, sink: set[Decimal], *, key: str | None = None, own_text: bool = False) -> None:
    if key in UNTRUSTED_KEYS:
        return
    if isinstance(value, Mapping):
        for k, v in value.items():
            _walk(v, sink, key=str(k), own_text=str(k) in OWN_TEXT_KEYS)
    elif isinstance(value, list | tuple):
        for item in value:
            _walk(item, sink, key=key, own_text=own_text)
    elif isinstance(value, bool):
        return
    elif isinstance(value, int | float | Decimal):
        sink.add(Decimal(str(value)).normalize())
    elif isinstance(value, str) and (own_text or _STRUCTURED.match(value)):
        sink.update(extract_figures(value))


def trusted_figures(evidence: Iterable[Mapping[str, Any]], *extra_texts: str) -> set[Decimal]:
    sink: set[Decimal] = set()
    for item in evidence:
        _walk(item, sink)
    for text in extra_texts:
        sink.update(extract_figures(text))
    return sink


def ungrounded_figures(answer: str, trusted: set[Decimal]) -> list[str]:
    """Figures in the answer with no trusted source, as plain strings in order of first appearance."""
    out: list[str] = []
    for value in _iter_figures(answer):
        if value == value.to_integral_value() and abs(value) <= SMALL_INTEGER_LIMIT:
            continue
        text = format(value, "f")
        if value not in trusted and text not in out:
            out.append(text)
    return out
