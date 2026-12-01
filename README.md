# Order intake

Steel bar orders arrive as PDFs, some of them scans, and someone retypes them
into the ERP. The data goes straight into fulfilment, so a wrong number becomes
wrong steel.

Extraction is the easy half. The hard part is deciding which fields are safe to
post without a human checking them. The extraction here is plain; the checking
layer is the point.

## Approach

"No mistakes allowed" cannot mean the reader is perfect, because no reader is.
It has to mean every error gets caught. At run time there is no correct answer
to compare against, so each value is checked three ways:

- **Against the page.** Does the value actually appear there, and how confident
  was the reader about those characters.
- **Against the document.** quantity x price = line total; lines sum to the
  declared total; the stated line count matches; line numbering is contiguous.
- **Against master data.** Product catalogue, customer list, and bar weight
  recomputed from diameter, length and the density of steel.

A failed check never discards anything. It routes that field to a person with
the reason attached. That is what makes a 200-line order reviewable: nobody
re-reads the order, they confirm the few fields that failed.

## Results

17 documents, 3,937 field observations, rules parser, no model calls:

```
auto_ok      3145   79.9%   correct, not flagged
caught        721   18.3%   wrong, flagged
false_alarm    67    1.7%   correct but flagged
escaped         4    0.1%   wrong and not flagged

cleared for unattended posting: 10 of 17, of which 0 were wrong
held for review:                 7 of 17, all 7 had a real error
```

Escapes matter more than accuracy, because an escape is the one outcome nobody
downstream can detect. The per-field table in the `evaluate.py` output says
which fields clear the bar and which always need a person.

## Bugs the eval found

All six came from running it rather than reading it.

1. An empty extraction read as a clean one. One scan lost its rows, so every
   arithmetic check had nothing to compare and returned clean, and the document
   was cleared for posting. An order that silently becomes empty is worse than
   one read wrong: the goods are never made and nobody is told.
2. Row grouping used a hardcoded 39px tolerance against 49px row spacing, so
   the slight rotation on a scan merged whole tables away. Now derived from the
   median word height on the page.
3. Flags on fields that were never extracted had nowhere to attach, so a
   missing VAT looked unreviewed.
4. A row was only recognised as a line item if it began with a position number
   and contained a unit. Five of seven scans had lost the thin "Pos" column, so
   they produced zero lines while the OCR had read the codes, quantities and
   prices correctly. Both fields are now optional for recognition.
5. Making them optional created 59 escapes: a missing unit came back as
   silence. A quantity with no unit is 300 of nothing.
   `check_line_fields_present` closes that.
6. `field_status` assigned severity outright, so a later warning could overwrite
   an earlier block. Severity now only escalates.

Bugs 1, 4 and 5 are the same mistake three times: a gap in the input turning
into silence instead of a flag.

## Run it with Docker

Tesseract is a native binary, not a Python package, so `pip install` is not
enough. This is the whole setup on a machine with none of it:

```bash
docker build -t order-intake .
docker run --rm -p 8077:8077 order-intake
```

Open <http://127.0.0.1:8077>. Built and tested on arm64.

## Run it from source

Needs Python 3.10 or newer, and Tesseract:

```bash
brew install tesseract tesseract-lang               # macOS
sudo apt install tesseract-ocr tesseract-ocr-ita    # Debian/Ubuntu
```

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python make_samples.py       # the corpus is generated, not committed
.venv/bin/python describe_samples.py   # optional: labels the documents in the UI
.venv/bin/python evaluate.py
.venv/bin/python -m uvicorn app:app --port 8077
```

On macOS, `Order Intake.command` does all of that on a double-click and shuts
itself down after 20 idle minutes.

Two documents to open first:

- `scanned/ord-001.pdf`. OCR reads a line total as `41280.00` where the page
  says `11280.00`. Six findings fire. Correct it and three clear, three remain,
  because a line is missing as well.
- `scanned/ord-009.pdf`. 210 lines, 1,175 fields, 954 verified automatically
  and 221 needing a person.

## Design notes

**Rules, not a model.** `structure.py` has two parsers behind one interface. The
rules parser keys on value shapes rather than column labels, so it handles both
layouts, costs nothing and cannot invent a number. It reaches 79.9% here, so the
UI does not offer the model at all. `structure_llm` stays for the case it is
actually for: layouts nobody has written rules for. Point this pipeline at an
invoice with codes like `WEB-01` and the rules extract zero lines, and the
checks refuse the empty result rather than passing it. It has never been run
against the live API, so every number above comes from the rules path.

**The model never sees the image.** It gets the OCR text, and every value it
returns is looked up again in the word list. Anything that cannot be located
keeps no box and is flagged. A hallucinated number has nowhere to attach.

**Tesseract rather than a stronger parser,** because it returns per-word
confidence and coordinates. Without those you cannot flag an uncertain field or
show a reviewer where a value came from. It also fails loudly: garbage that
looks like garbage, where a VLM returns a clean, plausible, wrong number.

**Confirming a field outranks the reader, not the document.** Confirming
silences low confidence and ungrounded values for that field, because a human
looking at the page beats Tesseract's opinion of it. It does not silence the
arithmetic: correcting one line total re-tests the order total that depended on
it.

**Not included:** a second independent reader with disagreement flagging, and
the actual ERP call. The send button downloads the payload instead, and refuses
while any blocking field is open.

## Limits

- Synthetic documents from `make_samples.py`. Real supplier PDFs are worse in
  ways this corpus does not know about. Customer names and VAT numbers are
  obvious placeholders.
- The review server keeps state in a dict: one user, no persistence.
- The weight check verifies the document against the catalogue, not the
  catalogue itself.
- The checking layer is covered by the eval. The UI had no tests, and six
  interaction bugs turned up by clicking through it.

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
