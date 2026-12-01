"""Turn words into an order, keeping a trail back to where each value was read.

Two structurers, and the choice between them is the point:

  rules  deterministic parsing of a layout we have seen before. No model, no
         cost, no invention. Preferred whenever it applies.
  llm    Claude reads the OCR TEXT (never the raw image) and returns JSON. Used
         for layouts the rules do not handle.

Both produce the same shape, and in both cases every value keeps the words it
came from, so the checks can ask "does this actually appear on the page?" and
the review UI can show the crop it was read out of.
"""

import json
import os
import re
from dataclasses import dataclass, field as dc_field

PRODUCT_CODE = re.compile(r"^[A-Z]{2}-[A-Z0-9]+-\d+-\d+$")
ORDER_NUMBER = re.compile(r"\bPO-\d{4}-\d+\b")
DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
VAT = re.compile(r"\b(?:IT\d{11}|CHE\d{9})\b")
DECIMAL = re.compile(r"^\d{1,3}(?:[.,]\d{3})*(?:[.,]\d{1,2})?$|^\d+(?:[.,]\d{1,2})?$")
INTEGER = re.compile(r"^\d+$")
UNITS = {"pcs", "kg", "pz"}


@dataclass
class Field:
    """One extracted value plus its provenance."""

    value: object
    raw: str  # exactly the characters that were read
    page: int = 0
    bbox: tuple = None  # union of the source word boxes, pixels at RENDER_DPI
    conf: float = 100.0  # lowest confidence among the source words

    def to_dict(self):
        return {
            "value": self.value,
            "raw": self.raw,
            "page": self.page,
            "bbox": list(self.bbox) if self.bbox else None,
            "conf": self.conf,
        }


@dataclass
class Order:
    header: dict = dc_field(default_factory=dict)  # name -> Field
    lines: list = dc_field(default_factory=list)  # list of {name -> Field}
    structurer: str = "rules"

    def to_dict(self):
        return {
            "structurer": self.structurer,
            "header": {k: v.to_dict() for k, v in self.header.items()},
            "lines": [{k: v.to_dict() for k, v in line.items()} for line in self.lines],
        }


def _from_words(words, value=None, cast=None):
    """Build a Field out of one or more Words, carrying box and confidence."""
    raw = " ".join(w.text for w in words)
    if value is None:
        value = cast(raw) if cast else raw
    return Field(
        value=value,
        raw=raw,
        page=words[0].page,
        bbox=(
            min(w.bbox[0] for w in words),
            min(w.bbox[1] for w in words),
            max(w.bbox[2] for w in words),
            max(w.bbox[3] for w in words),
        ),
        conf=min(w.conf for w in words),
    )


def _to_number(text):
    """Parse a money/quantity token. Handles 1.234,56 and 1234.56."""
    cleaned = text.strip()
    if "," in cleaned and "." in cleaned:
        cleaned = cleaned.replace(".", "").replace(",", ".")
    else:
        cleaned = cleaned.replace(",", ".")
    return float(cleaned)


# --------------------------------------------------------------------------
# rules structurer
# --------------------------------------------------------------------------

def structure_rules(doc):
    """Parse by value shape rather than by column label.

    Keying on shapes (a product code looks like a product code, a date looks
    like a date) survives both of our layouts and does not care what the header
    row is called. That is also why it degrades gracefully on a layout it has
    never seen: it finds fewer rows rather than inventing wrong ones.
    """
    order = Order(structurer="rules")
    rows = doc.lines()

    # --- header fields, found anywhere in the document ---
    for row in rows:
        for i, word in enumerate(row):
            text = word.text
            if "order_number" not in order.header and ORDER_NUMBER.fullmatch(text):
                order.header["order_number"] = _from_words([word])
            elif "order_date" not in order.header and DATE.fullmatch(text):
                order.header["order_date"] = _from_words([word])
            elif "customer_vat" not in order.header and VAT.fullmatch(text):
                order.header["customer_vat"] = _from_words([word])

    # --- declared totals, which are the document's own redundancy ---
    for row in rows:
        # Strip anything that is not a letter or digit before matching a label.
        # OCR read "Righe:" as "'Righe:" on one scan, the label never matched,
        # the declared count was never extracted, and a check that had nothing
        # to compare against then passed in silence. Labels are noisy; match
        # them loosely and let the checks be strict.
        labels = [re.sub(r"[^a-z0-9]", "", w.text.lower()) for w in row]
        if "righe" in labels:
            idx = labels.index("righe")
            for word in row[idx + 1:]:
                if INTEGER.fullmatch(word.text):
                    order.header["declared_line_count"] = _from_words([word], cast=int)
                    break
        if "peso" in labels:
            for word in row:
                if DECIMAL.fullmatch(word.text) and "." in word.text or (
                    DECIMAL.fullmatch(word.text) and len(word.text) > 3
                ):
                    order.header["declared_weight_kg"] = _from_words(
                        [word], value=_to_number(word.text)
                    )
                    break
        if "totale" in labels and any(w.text.upper() == "EUR" for w in row):
            candidates = [w for w in row if DECIMAL.fullmatch(w.text)]
            if candidates:
                word = candidates[-1]
                order.header["declared_total_eur"] = _from_words(
                    [word], value=_to_number(word.text)
                )

    # --- line items ---
    for row in rows:
        codes = [w for w in row if PRODUCT_CODE.fullmatch(w.text)]
        if not codes:
            continue
        code_word = codes[0]
        code_at = row.index(code_word)

        tail = row[code_at + 1:]
        numeric = [w for w in tail if DECIMAL.fullmatch(w.text)]
        if len(numeric) < 3:
            continue  # not enough of a row to be a line item at all

        # The position number and the unit are OPTIONAL for recognition.
        #
        # Requiring them threw away entire rows: on five of seven scans the thin
        # "Pos" column was lost in the degradation, and OCR drops "pcs" often
        # enough to matter, so every data row failed the test and the documents
        # came out with zero lines. A row carrying a product code, a quantity, a
        # price and a total IS a line item. A missing position or unit is
        # something for the checks to report - check_line_numbering and the
        # missing-field checks both do - not a reason to make the row vanish.
        # Same mistake as reading an empty result as a clean one: a gap in the
        # input was turning into silence instead of a flag.
        unit_words = [w for w in tail if w.text.lower() in UNITS]
        unit_word = unit_words[0] if unit_words else None

        quantity_word = price_word = total_word = None
        if unit_word is not None:
            before_unit = [w for w in numeric if w.bbox[0] < unit_word.bbox[0]]
            after_unit = [w for w in numeric if w.bbox[0] > unit_word.bbox[0]]
            if before_unit and len(after_unit) >= 2:
                quantity_word, price_word, total_word = (
                    before_unit[-1], after_unit[0], after_unit[-1])
        if quantity_word is None:
            # No usable unit to pivot on: fall back on column order, which is
            # quantity, then unit price, then line total.
            quantity_word, price_word, total_word = numeric[-3], numeric[-2], numeric[-1]

        description_words = [
            w for w in tail
            if w.bbox[2] <= quantity_word.bbox[0] and not DECIMAL.fullmatch(w.text)
        ]

        line = {
            "product_code": _from_words([code_word]),
            "quantity": _from_words([quantity_word], value=_to_number(quantity_word.text)),
            "unit_price_eur": _from_words([price_word], value=_to_number(price_word.text)),
            "line_total_eur": _from_words([total_word], value=_to_number(total_word.text)),
        }
        # Present only when actually read, so a check can notice the absence.
        if code_at > 0 and INTEGER.fullmatch(row[0].text):
            line["line_no"] = _from_words([row[0]], cast=int)
        if unit_word is not None:
            line["unit"] = _from_words([unit_word])
        if description_words:
            line["description"] = _from_words(description_words)
        order.lines.append(line)

    return order


# --------------------------------------------------------------------------
# llm structurer
# --------------------------------------------------------------------------

SCHEMA = {
    "type": "object",
    "properties": {
        "order_number": {"type": ["string", "null"]},
        "order_date": {"type": ["string", "null"]},
        "customer_vat": {"type": ["string", "null"]},
        "declared_line_count": {"type": ["integer", "null"]},
        "declared_weight_kg": {"type": ["number", "null"]},
        "declared_total_eur": {"type": ["number", "null"]},
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "line_no": {"type": "integer"},
                    "product_code": {"type": "string"},
                    "description": {"type": ["string", "null"]},
                    "quantity": {"type": "number"},
                    "unit": {"type": "string"},
                    "unit_price_eur": {"type": "number"},
                    "line_total_eur": {"type": "number"},
                },
                "required": [
                    "line_no", "product_code", "quantity",
                    "unit", "unit_price_eur", "line_total_eur",
                ],
            },
        },
    },
    "required": ["lines"],
}

PROMPT = """Below is the text of a purchase order for steel bars, read off the page by OCR.

Return the order as JSON matching the given schema. Rules:
- Copy values exactly as they appear. Do not correct, round or complete anything.
- If a value is not present in the text, use null. Never guess a value.
- Keep every line item, in document order.

OCR text:
---
{text}
---"""


def structure_llm(doc, model="claude-opus-5-5", max_tokens=16000):
    """NOT DEAD CODE - deliberately kept, deliberately not offered in the UI.

    The rules parser handles both layouts in this corpus and reaches 79.9%
    automatic clearing, for nothing per document and with no possibility of
    inventing a value. A model here would be slower, cost money per document,
    and fail more quietly. So the review screen no longer offers the choice:
    using a model where rules work is the wrong call, and a toggle that invites
    it is a trap.

    What it is for is the layout nobody has written rules for. Point this
    pipeline at an invoice whose product codes look like "WEB-01" instead of
    "BR-B450C-12-6000" and the rules extract zero lines - tested, and the
    checking layer correctly refuses the result rather than passing an empty
    order. That is the long tail Duferco actually described: many customers,
    many formats, changing over time. Writing a parser per format works for the
    three biggest suppliers and nothing else.

    So this stays as the demonstration that the reader is swappable, and that
    the checking layer does not care which one produced a value - it never
    trusted the reader to begin with. To use it: start the server with
    ALLOW_LLM=1 and an ANTHROPIC_API_KEY, or call structure(doc, use_llm=True)
    directly. It has never been run against the live API.
    How it works: it is given the OCR TEXT, never the image, so it cannot
    report anything the OCR did not see, and every value it returns is looked
    up again in the word list. A value that cannot be found keeps no box and no
    confidence, which the grounding check then flags. That is the
    anti-invention property, and it is structural rather than a matter of
    prompting - a hallucinated number has nowhere to attach.
    """
    from anthropic import Anthropic

    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise RuntimeError(
            "ANTHROPIC_API_KEY is not set in this shell. "
            "Export it yourself and re-run; this script never reads it from a file."
        )

    client = Anthropic()
    tool = {
        "name": "emit_order",
        "description": "Return the structured purchase order.",
        "input_schema": SCHEMA,
    }
    message = client.messages.create(
        model=model,
        max_tokens=max_tokens,
        tools=[tool],
        tool_choice={"type": "tool", "name": "emit_order"},
        messages=[{"role": "user", "content": PROMPT.format(text=doc.text)}],
    )
    payload = next(b.input for b in message.content if b.type == "tool_use")
    return _ground(payload, doc)


def _ground(payload, doc):
    """Attach provenance by finding each value's characters in the word list."""
    by_text = {}
    for word in doc.words:
        by_text.setdefault(word.text, []).append(word)

    def find(value):
        if value is None:
            return None
        for candidate in (str(value), ("%.2f" % value) if isinstance(value, float) else None):
            if candidate and candidate in by_text:
                return by_text[candidate][0]
        return None

    def make(value):
        word = find(value)
        if word is None:
            # Not traceable to anything on the page. Deliberately left without a
            # box so the grounding check can see it.
            return Field(value=value, raw=str(value), page=0, bbox=None, conf=0.0)
        return _from_words([word], value=value)

    order = Order(structurer="llm")
    for name in (
        "order_number", "order_date", "customer_vat",
        "declared_line_count", "declared_weight_kg", "declared_total_eur",
    ):
        if payload.get(name) is not None:
            order.header[name] = make(payload[name])

    for raw_line in payload.get("lines", []):
        line = {}
        for name, value in raw_line.items():
            if value is not None:
                line[name] = make(value)
        if line:
            order.lines.append(line)
    return order


def structure(doc, use_llm=False, **kwargs):
    return structure_llm(doc, **kwargs) if use_llm else structure_rules(doc)


if __name__ == "__main__":
    import sys
    from ocr import read_document

    use_llm = "--llm" in sys.argv
    path = [a for a in sys.argv[1:] if not a.startswith("--")][0]
    doc = read_document(path)
    order = structure(doc, use_llm=use_llm)
    print("%s  source=%s  structurer=%s" % (doc.path.name, doc.source, order.structurer))
    print("header:", {k: v.value for k, v in order.header.items()})
    print("lines found:", len(order.lines))
    for line in order.lines[:4]:
        print("  ", {k: v.value for k, v in line.items()})
