"""The checking layer. This is the product; the extraction is a commodity.

There is no ground truth available at run time, so nothing here compares against
a right answer. Instead every value is checked against three things that are
available:

  the pixels      does this value actually appear on the page, and how
                  confident was the reader about the characters
  the document    orders carry their own redundancy: quantity x price = line
                  total, lines sum to the declared total, a stated line count
  the master data the catalogue of products the company actually makes, and
                  the physics of a steel bar

A failing check does not discard anything. It routes the field to a human WITH
THE REASON, which is what makes reviewing a 200-line order affordable: only the
fields that failed are ever looked at.
"""

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
CATALOGUE = json.loads((HERE / "catalogue.json").read_text())
CUSTOMERS = {c["vat"]: c for c in json.loads((HERE / "customers.json").read_text())["customers"]}
PRODUCTS = {p["code"]: p for p in CATALOGUE["products"]}
DENSITY = CATALOGUE["density_kg_m3"]
VALID_UNITS = set(CATALOGUE["valid_units"])

MONEY_TOLERANCE = 0.02      # euro cents, for rounding
WEIGHT_TOLERANCE_PCT = 0.5  # percent, because declared weight is itself rounded
LOW_CONF = 70.0             # tesseract confidence below this is not trustworthy
VAT_RE = re.compile(r"^(?:IT\d{11}|CHE\d{9})$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

BLOCK = "block"  # must not reach the ERP unattended
WARN = "warn"    # worth a human glance, not necessarily wrong


@dataclass
class Finding:
    code: str
    severity: str
    message: str
    fields: tuple = ()  # field paths this implicates
    # The numbers behind the finding, already formatted. `message` is written
    # for whoever is debugging; the review screen needs the same figures in a
    # sentence a clerk can act on, and "the sum does not match" without the two
    # sums is useless to them. Keeping them structured means the screen can say
    # it in Italian without parsing English prose back apart.
    data: dict = None

    def to_dict(self):
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "fields": list(self.fields),
            "data": self.data or {},
        }


def unit_weight_kg(product):
    radius_m = (product["diameter_mm"] / 1000.0) / 2.0
    length_m = product["length_mm"] / 1000.0
    return math.pi * radius_m**2 * length_m * DENSITY


# --------------------------------------------------------------------------
# against the pixels
# --------------------------------------------------------------------------

def check_grounding(order, doc):
    """Every value must be findable on the page.

    This is the anti-invention check. A reader that returns a number which does
    not appear anywhere in the text did not read it; it produced it. Cheap string
    work, and the single most valuable check in the file.
    """
    findings = []
    haystack = doc.text
    for path, fld in iter_fields(order):
        if fld.bbox is None:
            findings.append(Finding(
                "not_grounded", BLOCK,
                "%s = %r could not be located anywhere on the page" % (path, fld.value),
                (path,),
            ))
        elif fld.raw and fld.raw not in haystack:
            findings.append(Finding(
                "not_in_text", BLOCK,
                "%s was read as %r, which does not appear in the page text" % (path, fld.raw),
                (path,),
            ))
    return findings


def check_confidence(order, doc):
    """The reader's own uncertainty, which needs no ground truth to consult."""
    if doc.source != "ocr":
        return []
    return [
        Finding(
            "low_ocr_confidence", BLOCK,
            "%s = %r read at %.0f%% confidence (threshold %.0f%%)" % (path, fld.value, fld.conf, LOW_CONF),
            (path,),
            {"conf": "%.0f" % fld.conf, "threshold": "%.0f" % LOW_CONF},
        )
        for path, fld in iter_fields(order)
        if fld.conf < LOW_CONF
    ]


# --------------------------------------------------------------------------
# against the document's own redundancy
# --------------------------------------------------------------------------

def check_extraction_produced_something(order, doc):
    """Nothing extracted must never read as nothing wrong.

    This is the failure the eval caught: a scan whose table rows were lost
    produced zero line items, every arithmetic check had nothing to compare and
    returned clean, and the document was cleared for unattended posting. An
    order that silently becomes empty is worse than one that is misread, because
    the goods are never made and no one is told.
    """
    findings = []
    if not order.lines:
        findings.append(Finding(
            "no_lines_extracted", BLOCK,
            "no line items were extracted at all; an empty result is not a clean result",
        ))
    # At least one of the document's own totals must be available, or there is
    # nothing to verify the table against.
    if (
        "declared_total_eur" not in order.header
        and "declared_line_count" not in order.header
    ):
        findings.append(Finding(
            "no_crosscheck_available", BLOCK,
            "the document gives neither a total nor a line count, so the extracted "
            "table cannot be cross-checked by anything",
        ))
    return findings


def check_line_arithmetic(order):
    """quantity x unit price must equal the line total."""
    findings = []
    for i, line in enumerate(order.lines):
        if not {"quantity", "unit_price_eur", "line_total_eur"} <= set(line):
            continue
        expected = line["quantity"].value * line["unit_price_eur"].value
        actual = line["line_total_eur"].value
        if abs(expected - actual) > MONEY_TOLERANCE:
            findings.append(Finding(
                "line_total_mismatch", BLOCK,
                "line %d: %g x %.2f = %.2f but the document says %.2f"
                % (i + 1, line["quantity"].value, line["unit_price_eur"].value, expected, actual),
                ("lines[%d].quantity" % i,
                 "lines[%d].unit_price_eur" % i,
                 "lines[%d].line_total_eur" % i),
                {"quantity": "%g" % line["quantity"].value,
                 "unit_price": "%.2f" % line["unit_price_eur"].value,
                 "expected": "%.2f" % expected,
                 "actual": "%.2f" % actual},
            ))
    return findings


def check_order_total(order):
    """The declared total is a checksum over every line in the table.

    When this reconciles, hundreds of line items have been verified by one sum.
    That is what makes 'no mistakes allowed' affordable at 200 lines.
    """
    declared = order.header.get("declared_total_eur")
    if declared is None:
        return [Finding("no_declared_total", WARN,
                        "the document states no order total, so the lines cannot be cross-checked")]
    totals = [l["line_total_eur"].value for l in order.lines if "line_total_eur" in l]
    if not totals:
        return []
    summed = sum(totals)
    if abs(summed - declared.value) > max(MONEY_TOLERANCE, abs(declared.value) * 1e-6):
        return [Finding(
            "order_total_mismatch", BLOCK,
            "line totals sum to %.2f but the document declares %.2f (difference %.2f)"
            % (summed, declared.value, summed - declared.value),
            ("header.declared_total_eur",),
            {"summed": "%.2f" % summed,
             "declared": "%.2f" % declared.value,
             "difference": "%+.2f" % (summed - declared.value),
             "lines": "%d" % len(totals)},
        )]
    return []


def check_line_count(order):
    """A stated count catches a row that was dropped rather than misread."""
    declared = order.header.get("declared_line_count")
    if declared is None:
        return [Finding("no_declared_line_count", WARN,
                        "the document states no line count, so a dropped row would go unnoticed")]
    if len(order.lines) != declared.value:
        return [Finding(
            "line_count_mismatch", BLOCK,
            "extracted %d line items but the document declares %d"
            % (len(order.lines), declared.value),
            ("header.declared_line_count",),
            {"found": "%d" % len(order.lines), "declared": "%d" % declared.value},
        )]
    return []


def check_line_numbering(order):
    """Positions should run 1..n with no gaps; a gap means a row went missing."""
    numbers = [l["line_no"].value for l in order.lines if "line_no" in l]
    if not numbers:
        return []
    expected = list(range(1, len(numbers) + 1))
    if numbers != expected:
        missing = sorted(set(range(1, max(numbers) + 1)) - set(numbers))
        return [Finding(
            "line_numbering_gap", BLOCK,
            "line positions are not contiguous; missing %s" % (missing or "n/a"),
        )]
    return []


# --------------------------------------------------------------------------
# against the master data and the physics
# --------------------------------------------------------------------------

def check_catalogue(order):
    findings = []
    for i, line in enumerate(order.lines):
        code_field = line.get("product_code")
        if code_field is None:
            continue
        product = PRODUCTS.get(code_field.value)
        if product is None:
            findings.append(Finding(
                "unknown_product", BLOCK,
                "line %d: %r is not a product we make" % (i + 1, code_field.value),
                ("lines[%d].product_code" % i,),
            ))
            continue
        if "unit" in line and line["unit"].value.lower() not in VALID_UNITS:
            findings.append(Finding(
                "bad_unit", BLOCK,
                "line %d: unit %r is not one of %s"
                % (i + 1, line["unit"].value, sorted(VALID_UNITS)),
                ("lines[%d].unit" % i,),
            ))
        if "unit_price_eur" in line:
            listed = product["unit_price_eur"]
            quoted = line["unit_price_eur"].value
            if abs(listed - quoted) > MONEY_TOLERANCE:
                findings.append(Finding(
                    "price_off_catalogue", WARN,
                    "line %d: %s is listed at %.2f but the order says %.2f "
                    "(a negotiated price is possible, so this is a glance not a block)"
                    % (i + 1, code_field.value, listed, quoted),
                    ("lines[%d].unit_price_eur" % i,),
                    {"listed": "%.2f" % listed, "quoted": "%.2f" % quoted,
                     "code": str(code_field.value)},
                ))
        if "quantity" in line and line["quantity"].value <= 0:
            findings.append(Finding(
                "bad_quantity", BLOCK,
                "line %d: quantity %r is not positive" % (i + 1, line["quantity"].value),
                ("lines[%d].quantity" % i,),
            ))
    return findings


def check_physical_weight(order):
    """Recompute the tonnage from geometry and density.

    Dimensions and weight are two independent statements about the same steel, so
    each one checks the other without any model or any human.
    """
    declared = order.header.get("declared_weight_kg")
    if declared is None:
        return [Finding("no_declared_weight", WARN,
                        "the document states no total weight, losing an independent cross-check")]
    computed = 0.0
    for line in order.lines:
        product = PRODUCTS.get(line.get("product_code").value) if "product_code" in line else None
        if product is None or "quantity" not in line:
            return []  # already flagged elsewhere; do not pile on
        computed += line["quantity"].value * unit_weight_kg(product)
    if computed <= 0:
        return []
    drift_pct = abs(computed - declared.value) / declared.value * 100
    if drift_pct > WEIGHT_TOLERANCE_PCT:
        return [Finding(
            "weight_mismatch", BLOCK,
            "geometry implies %.1f kg but the document declares %.1f kg (%.1f%% apart)"
            % (computed, declared.value, drift_pct),
            ("header.declared_weight_kg",),
            {"computed": "%.1f" % computed, "declared": "%.1f" % declared.value,
             "drift": "%.1f" % drift_pct},
        )]
    return []


def check_formats(order):
    findings = []
    vat = order.header.get("customer_vat")
    if vat is not None:
        if not VAT_RE.match(str(vat.value)):
            findings.append(Finding(
                "bad_vat_format", BLOCK,
                "VAT %r does not match an IT or CHE pattern" % vat.value,
                ("header.customer_vat",),
            ))
        elif str(vat.value) not in CUSTOMERS:
            # A single misread digit still satisfies the pattern, so the format
            # check alone lets it through. Only the customer master data knows
            # the difference, and this was the largest remaining hole in the eval.
            findings.append(Finding(
                "unknown_customer", BLOCK,
                "VAT %r has a valid shape but is not in the customer master data"
                % vat.value,
                ("header.customer_vat",),
            ))
    date = order.header.get("order_date")
    if date is not None and not DATE_RE.match(str(date.value)):
        findings.append(Finding(
            "bad_date_format", BLOCK,
            "date %r is not YYYY-MM-DD" % date.value,
            ("header.order_date",),
        ))
    # An order with no reference or no identifiable customer cannot be posted at
    # all, so these block rather than warn. The eval found these arriving as
    # silent absences: OCR mangled the VAT past the point where the pattern
    # matched, no field was produced, and nothing objected to its absence.
    for name in ("order_number", "customer_vat"):
        if name not in order.header:
            findings.append(Finding(
                "missing_required_field", BLOCK,
                "%s was not found in the document, so the order cannot be posted"
                % name,
                ("header.%s" % name,),
            ))
    for name in ("order_date", "declared_total_eur"):
        if name not in order.header:
            findings.append(Finding(
                "missing_header_field", WARN,
                "%s was not found in the document" % name,
                ("header.%s" % name,),
            ))
    return findings


def check_line_fields_present(order):
    """Every extracted line must carry the fields the ERP needs.

    The parser deliberately accepts a row that is missing its position number
    or its unit, because throwing the whole row away was worse. But accepting
    the row cannot mean accepting the gap: a quantity with no unit is 300 of
    nothing, and the ERP has no way to know. So the parser stays permissive and
    this check stays strict - the gap arrives as a flag on the exact field,
    which is the only form a human can act on.

    This was added after making `unit` optional produced 59 escapes in one run:
    the rows came back, and the missing units came back as silence.
    """
    findings = []
    required = ("product_code", "quantity", "unit", "unit_price_eur", "line_total_eur")
    for i, line in enumerate(order.lines):
        for name in required:
            if name not in line:
                findings.append(Finding(
                    "missing_line_field", BLOCK,
                    "line %d has no %s, so it cannot be posted as read" % (i + 1, name),
                    ("lines[%d].%s" % (i, name),),
                ))
        if "line_no" not in line:
            # Not fulfilment data, but losing it costs us the numbering
            # crosscheck, and a lost crosscheck is worth saying out loud.
            findings.append(Finding(
                "missing_line_no", WARN,
                "line %d has no position number, so the numbering check cannot "
                "see whether a row is missing around it" % (i + 1),
                ("lines[%d].line_no" % i,),
            ))
    return findings


# --------------------------------------------------------------------------
# driver
# --------------------------------------------------------------------------

def iter_fields(order):
    for name, fld in order.header.items():
        yield "header.%s" % name, fld
    for i, line in enumerate(order.lines):
        for name, fld in line.items():
            yield "lines[%d].%s" % (i, name), fld


def run_checks(order, doc):
    findings = []
    findings += check_extraction_produced_something(order, doc)
    findings += check_grounding(order, doc)
    findings += check_confidence(order, doc)
    findings += check_line_arithmetic(order)
    findings += check_order_total(order)
    findings += check_line_count(order)
    findings += check_line_numbering(order)
    findings += check_catalogue(order)
    findings += check_physical_weight(order)
    findings += check_formats(order)
    findings += check_line_fields_present(order)
    return findings


def field_status(order, findings):
    """Per-field verdict, which is what the review UI shows."""
    status = {path: {"status": "ok", "reasons": []} for path, _ in iter_fields(order)}
    for finding in findings:
        for path in finding.fields:
            # A finding may name a field that was never extracted - that is the
            # whole point of the missing-field checks - so create the entry
            # rather than discarding the flag. Dropping these made absent
            # fields look unflagged in the eval even though a check had fired.
            entry = status.setdefault(path, {"status": "ok", "reasons": []})
            # Severity only ever escalates. Assigning it outright let a later
            # WARN overwrite an earlier BLOCK on the same field - a unit price
            # read at low confidence (block) that also differs from the
            # catalogue (warn) came out as a mere "glance", because the
            # catalogue check runs after the confidence check. A field that
            # must not be posted unattended cannot be downgraded by a softer
            # finding arriving later.
            if finding.severity == BLOCK:
                entry["status"] = "flagged"
            elif entry["status"] != "flagged":
                entry["status"] = "glance"
            entry["reasons"].append(finding.message)
    return status


def verdict(findings):
    """The only question that matters: can this go in unattended?"""
    blocks = [f for f in findings if f.severity == BLOCK]
    return {
        "can_post_unattended": not blocks,
        "blocking": len(blocks),
        "glances": len([f for f in findings if f.severity == WARN]),
    }


if __name__ == "__main__":
    import sys
    from ocr import read_document
    from structure import structure

    path = [a for a in sys.argv[1:] if not a.startswith("--")][0]
    doc = read_document(path)
    order = structure(doc, use_llm="--llm" in sys.argv)
    findings = run_checks(order, doc)
    v = verdict(findings)

    print("%s  source=%s  lines=%d" % (doc.path.name, doc.source, len(order.lines)))
    print("unattended: %s   blocking=%d  glances=%d"
          % ("YES" if v["can_post_unattended"] else "NO", v["blocking"], v["glances"]))
    for f in findings:
        print("  [%s] %s" % (f.severity.upper(), f.message))
