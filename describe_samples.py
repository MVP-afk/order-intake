"""Write samples/index.json so the review screen can label the examples usefully.

"ord-001 - scansione" tells a first-time user nothing: not how big it is, not
whether it is the interesting one, not whether it is worth clicking. This runs
the pipeline over every sample once and records what actually happens, so the
dropdown can say "6 righe, l'OCR sbaglia un totale, 6 controlli bloccanti"
instead of a filename.

Run after make_samples.py:
    .venv/bin/python describe_samples.py
"""

import json
from pathlib import Path

from checks import BLOCK, run_checks
from ocr import read_document
from structure import structure

ROOT = Path(__file__).resolve().parent
SAMPLES = ROOT / "samples"
TRUTH = ROOT / "truth"


def describe(pdf):
    truth = json.loads((TRUTH / ("%s.json" % pdf.stem)).read_text())
    doc = read_document(pdf)
    order = structure(doc)
    findings = run_checks(order, doc)
    blocking = [f for f in findings if f.severity == BLOCK]

    true_lines = len(truth["lines"])
    found_lines = len(order.lines)
    kind = pdf.parent.name

    if not blocking:
        verdict = "pulito, passa tutti i controlli"
    elif found_lines == 0:
        verdict = "estrazione fallita: nessuna riga letta"
    elif found_lines < true_lines:
        verdict = "%d righe su %d lette, %d controlli bloccanti" % (
            found_lines, true_lines, len(blocking))
    else:
        verdict = "%d controlli bloccanti" % len(blocking)

    return {
        "path": "%s/%s" % (kind, pdf.name),
        "kind": kind,
        "true_lines": true_lines,
        "found_lines": found_lines,
        "blocking": len(blocking),
        "clean": not blocking,
        "customer": truth["customer_name"],
        "verdict": verdict,
    }


def main():
    rows = []
    for kind in ("native", "scanned"):
        for pdf in sorted((SAMPLES / kind).glob("*.pdf")):
            row = describe(pdf)
            rows.append(row)
            print("%-24s %s" % (row["path"], row["verdict"]))
    (SAMPLES / "index.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False))
    print("\nwrote samples/index.json (%d documents)" % len(rows))


if __name__ == "__main__":
    main()
