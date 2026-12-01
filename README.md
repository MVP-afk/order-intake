# Order intake

Reads steel bar orders out of PDFs, checks every value it extracted, and shows a
person only the fields that failed a check.

Some orders are digital PDFs, some are scans that need OCR. The data goes
straight into an ERP, so the useful question is not "what does the document say"
but "which of these values is safe to post without someone looking at it".

![The review screen: a flagged value beside the page it was read from](docs/01-review.png)

The OCR read a line total as `41280.00` at 45% confidence. The page says
`11280.00`, and quantity x price agrees with the page. Four independent checks
object, and the value is shown next to where it came from.

## Quick start

Needs only Docker. The image includes Tesseract, which is a native binary and
cannot come from `pip`.

```bash
docker build -t order-intake .
docker run --rm -p 8077:8077 order-intake
```

Open <http://127.0.0.1:8077>.

## From source

Python 3.10+ and Tesseract:

```bash
brew install tesseract tesseract-lang               # macOS
sudo apt install tesseract-ocr tesseract-ocr-ita    # Debian/Ubuntu
```

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python make_samples.py       # generates the sample corpus
.venv/bin/python describe_samples.py   # labels it for the UI (optional)
.venv/bin/python -m uvicorn app:app --port 8077
```

On macOS, double-click `Order Intake.command` instead.

## Using it

Drop one or more PDFs on the page, or pick a generated sample. Each document is
read, checked, and listed with how many fields need attention. Open one and you
get the flagged fields beside the page they were read from, with the value boxed
in red. Confirm or correct each one; a correction re-runs the checks.
`Invia all'ERP` downloads the payload that would be posted, and refuses while a
blocking field is open.

![The queue after several documents](docs/02-queue.png)

Two samples worth opening first:

- `scanned/ord-001.pdf` — OCR misreads a line total. Six checks object.
- `scanned/ord-009.pdf` — 210 lines, 1,175 fields, 221 needing a person.

![Counters on a 210-line scan](docs/03-counters.png)

## What it checks

- **The page.** Whether the value appears there at all, and the reader's
  confidence in those characters.
- **The document.** quantity x price = line total; lines sum to the declared
  total; the declared line count matches; line numbering is contiguous.
- **Master data.** Product catalogue, customer list, and bar weight recomputed
  from diameter, length and the density of steel.

Nothing is ever discarded for failing a check. The field is routed to a person
with the reason attached.

## Results

17 documents, 3,937 field observations: **79.9% cleared automatically, 0.1%
escaped.** Of the 10 documents cleared for unattended posting, 0 were wrong.

See [NOTES.md](NOTES.md) for the full table, the design reasoning, and the six
bugs the evaluation turned up.

## Limits

- The sample documents are synthetic. Real supplier PDFs are worse in ways this
  corpus does not know about.
- The server keeps state in memory: one user, no persistence.
- Line items are recognised by value shape, so a layout with very different
  product codes extracts nothing. It refuses the empty result rather than
  passing it.

## Files

```
ocr.py               PDF to words, with page, box and confidence
structure.py         words to an order; rules parser and LLM parser
checks.py            the checking layer
evaluate.py          scores against ground truth, reports escapes
make_samples.py      generates the corpus and its ground truth
describe_samples.py  labels each sample by running the pipeline over it
app.py               review UI: upload, page view, corrections, export
labels.py            Italian labels for fields and findings
```
