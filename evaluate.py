"""Score the pipeline against known answers and report the number that matters.

Accuracy is the wrong headline. Four outcomes matter, and they are not equally
bad:

  auto_ok      right, and not flagged      -> the work the system saved
  caught       wrong, and flagged          -> the system did its job
  false_alarm  right, but flagged          -> costs a human a few seconds
  ESCAPED      wrong, and NOT flagged      -> the only genuinely bad outcome

A field type with escapes cannot be posted unattended, whatever its accuracy.
A field type with zero escapes can be, even if its accuracy is mediocre, because
every error lands in front of a person with a reason attached.

Usage:
    python evaluate.py              # rules structurer, every sample
    python evaluate.py --llm        # Claude structurer (needs ANTHROPIC_API_KEY)
    python evaluate.py --only scanned
"""

import json
import sys
from collections import defaultdict
from pathlib import Path

from checks import field_status, run_checks, verdict
from ocr import read_document
from structure import structure

ROOT = Path(__file__).resolve().parent
SAMPLES = ROOT / "samples"
TRUTH = ROOT / "truth"

MONEY_EPS = 0.02
COMPARED_HEADER = ("order_number", "order_date", "customer_vat",
                   "declared_line_count", "declared_weight_kg", "declared_total_eur")
COMPARED_LINE = ("product_code", "quantity", "unit", "unit_price_eur", "line_total_eur")


def same(a, b):
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) <= MONEY_EPS
    return str(a).strip() == str(b).strip()


def compare(order, truth, status):
    """Classify every field we care about into one of the four outcomes."""
    rows = []

    for name in COMPARED_HEADER:
        path = "header.%s" % name
        expected = truth.get(name)
        flagged = status.get(path, {}).get("status") in ("flagged", "glance")
        if name not in order.header:
            rows.append((name, "missing", flagged))
            continue
        correct = same(order.header[name].value, expected)
        rows.append((name, "ok" if correct else "wrong", flagged))

    extracted_by_no = {
        line["line_no"].value: line for line in order.lines if "line_no" in line
    }
    index_of = {
        line["line_no"].value: i for i, line in enumerate(order.lines) if "line_no" in line
    }

    for truth_line in truth["lines"]:
        no = truth_line["line_no"]
        line = extracted_by_no.get(no)
        for name in COMPARED_LINE:
            if line is None:
                # The whole row went missing. Was anything flagged at all? A
                # dropped row is only "caught" if some document-level check
                # noticed, which is why line_count and numbering checks exist.
                row_flagged = any(
                    v["status"] == "flagged" for v in status.values()
                )
                rows.append((name, "missing", row_flagged))
                continue
            path = "lines[%d].%s" % (index_of[no], name)
            flagged = status.get(path, {}).get("status") in ("flagged", "glance")
            if name not in line:
                rows.append((name, "missing", flagged))
                continue
            correct = same(line[name].value, truth_line[name])
            rows.append((name, "ok" if correct else "wrong", flagged))

    return rows


def outcome(state, flagged):
    if state == "ok":
        return "false_alarm" if flagged else "auto_ok"
    return "caught" if flagged else "escaped"


def main():
    use_llm = "--llm" in sys.argv
    only = None
    if "--only" in sys.argv:
        only = sys.argv[sys.argv.index("--only") + 1]

    per_field = defaultdict(lambda: defaultdict(int))
    totals = defaultdict(int)
    doc_rows = []

    kinds = [k for k in ("native", "scanned") if only in (None, k)]
    for kind in kinds:
        for pdf in sorted((SAMPLES / kind).glob("*.pdf")):
            truth = json.loads((TRUTH / ("%s.json" % pdf.stem)).read_text())
            doc = read_document(pdf)
            order = structure(doc, use_llm=use_llm)
            findings = run_checks(order, doc)
            status = field_status(order, findings)
            v = verdict(findings)

            rows = compare(order, truth, status)
            doc_escaped = 0
            for name, state, flagged in rows:
                kind_of = outcome(state, flagged)
                per_field[name][kind_of] += 1
                totals[kind_of] += 1
                if kind_of == "escaped":
                    doc_escaped += 1

            fully_correct = all(state == "ok" for _, state, _ in rows)
            doc_rows.append({
                "doc": "%s/%s" % (kind, pdf.name),
                "source": doc.source,
                "lines_truth": len(truth["lines"]),
                "lines_found": len(order.lines),
                "unattended": v["can_post_unattended"],
                "fully_correct": fully_correct,
                "escaped": doc_escaped,
            })

    # ---------------- report ----------------
    print("=" * 78)
    print("ORDER INTAKE - EVALUATION   structurer=%s" % ("llm" if use_llm else "rules"))
    print("=" * 78)

    print("\nPER DOCUMENT")
    print("%-26s %-9s %6s %6s %-11s %-8s" %
          ("document", "source", "lines", "found", "unattended", "escaped"))
    for row in doc_rows:
        print("%-26s %-9s %6d %6d %-11s %-8d" % (
            row["doc"], row["source"], row["lines_truth"], row["lines_found"],
            "YES" if row["unattended"] else "no", row["escaped"]))

    print("\nPER FIELD TYPE")
    print("%-22s %8s %8s %12s %8s   %s" %
          ("field", "auto_ok", "caught", "false_alarm", "ESCAPED", "unattended?"))
    for name in COMPARED_HEADER + COMPARED_LINE:
        counts = per_field.get(name)
        if not counts:
            continue
        escaped = counts.get("escaped", 0)
        print("%-22s %8d %8d %12d %8d   %s" % (
            name,
            counts.get("auto_ok", 0), counts.get("caught", 0),
            counts.get("false_alarm", 0), escaped,
            "SAFE" if escaped == 0 else "NEEDS A HUMAN"))

    total_fields = sum(totals.values())
    print("\nTOTALS over %d field observations" % total_fields)
    for name in ("auto_ok", "caught", "false_alarm", "escaped"):
        count = totals.get(name, 0)
        print("  %-12s %6d   %5.1f%%" % (name, count, 100.0 * count / max(total_fields, 1)))

    # The safety question, which is the one a business owner actually asks.
    cleared = [r for r in doc_rows if r["unattended"]]
    wrong_and_cleared = [r for r in cleared if not r["fully_correct"]]
    print("\nTHE SAFETY QUESTION")
    print("  documents the system cleared for unattended posting: %d of %d"
          % (len(cleared), len(doc_rows)))
    print("  of those, how many were actually wrong:               %d" % len(wrong_and_cleared))
    if cleared and not wrong_and_cleared:
        print("  -> everything it waved through was correct. The errors it let past")
        print("     itself, it also refused to wave through.")
    for row in wrong_and_cleared:
        print("  !! %s was cleared but is wrong" % row["doc"])

    held = [r for r in doc_rows if not r["unattended"]]
    print("\n  documents held for review: %d of %d (%.0f%%)"
          % (len(held), len(doc_rows), 100.0 * len(held) / max(len(doc_rows), 1)))
    print("  of those, how many genuinely contained an error: %d"
          % len([r for r in held if not r["fully_correct"]]))


if __name__ == "__main__":
    main()
