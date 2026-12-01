# Order intake: extraction with a checking layer

Steel-bar orders arrive as PDFs, some of them scans, and someone retypes them
into the ERP. Extraction is the easy half. The hard half is that the data goes
straight into fulfilment, so a wrong number becomes wrong steel — which means
the deliverable is not "the AI reads the documents" but **a defensible answer to
which fields are safe to post without a human looking at them**.

That is what this builds. The extraction is deliberately unglamorous; the
checking layer is the product.

## The reframe

"No mistakes allowed" cannot mean "the reader is perfect" — no reader is. It has
to mean **every error is caught before it reaches the ERP**. Those are different
engineering problems and only the second one is solvable.

So nothing here compares against a right answer at run time, because at run time
there isn't one. Every value is checked against the three things that *are*
available:

| against | checks |
| --- | --- |
| **the pixels** | does this value actually appear on the page; how confident was the reader about those characters |
| **the document** | quantity x price = line total; lines sum to the declared total; the stated line count; contiguous line numbering |
| **the master data** | the product catalogue, the customer list, and the physics — bar mass recomputed from diameter, length and density |

A failed check never discards anything. It routes that field to a person **with
the reason attached**, which is what makes a 200-line order reviewable: nobody
re-reads the order, they confirm the six fields that failed.

## Results

17 documents, 3,937 field observations, rules structurer, no model calls:

```
auto_ok       3145    79.9%   right, not flagged  -> work saved
caught         721    18.3%   wrong, flagged      -> the system did its job
false_alarm     67     1.7%   right, but flagged  -> costs a few seconds
escaped          4     0.1%   wrong, NOT flagged  -> the only bad outcome

documents cleared for unattended posting: 10 of 17
of those, how many were actually wrong:    0
documents held for review:                 7 of 17
of those, how many really had an error:    7
```

Accuracy is not the headline. **Escapes** are, because an escape is the only
outcome nobody downstream can detect. The per-field-type table in the eval output
says which fields clear the bar and which always need a person — that table is
the actual deliverable, and it is the thing you can take to a business owner.

The four remaining escapes all sit inside documents that were held for review
anyway, so no wrong order was ever cleared. They are still reported rather than
rounded away.

## What the eval caught

It was worth writing before it was worth trusting. Six real bugs, every one found
by running the thing rather than by reading it:

1. **An empty result read as a clean result.** One scan lost its table rows, so
   zero line items were extracted, every arithmetic check had nothing to compare
   and returned clean, and the document was cleared for unattended posting. An
   order that silently becomes empty is worse than one that is misread: the
   goods are never made and nobody is told. Fixed by making absence explicit —
   see `check_extraction_produced_something`.
2. **A tolerance that was almost right.** Row grouping used a hardcoded 39px
   against ~49px row spacing, so the slight rotation on a scan merged whole
   tables away. Now derived from the median word height on the page.
3. **Flags on absent fields were dropped.** A check fired about a missing VAT,
   but the status map was built only from fields that existed, so the flag had
   nowhere to attach and the field looked unreviewed.

4. **The parser was throwing away whole rows over a missing column.** A line
   item was only recognised if the row began with a position number and
   contained a unit word. On five of seven scans the thin "Pos" column was lost
   in the degradation, so **every data row failed the test and those documents
   came out with zero lines** - while the OCR had read the product codes,
   quantities and prices perfectly. Position and unit are now optional for
   recognition. Lines extracted from the 210-line scan went from 108 to 178,
   and auto-clearing across the corpus went from 74.6% to 79.9%.

   This one was found by writing `describe_samples.py` - a labelling helper for
   the dropdown, not a test. Printing one honest line per document made it
   obvious that most of the scanned corpus was reading as empty, which four
   runs of the eval had reported without ever making legible.

5. **Fixing that opened a new escape path, the same way.** With `unit` optional,
   a row whose unit OCR had dropped came back complete-looking and unflagged:
   escapes jumped from 4 to 63 in one run, 59 of them units. A quantity with no
   unit is 300 of nothing. `check_line_fields_present` now flags every missing
   line field, and escapes went back to 4. The parser is permissive and the
   checks are strict - that split is the design, and breaking it broke the
   guarantee immediately.

6. **A warning could overwrite a block.** `field_status` assigned each field's
   severity outright, so a later, softer finding replaced an earlier blocking
   one: a unit price read at 51% confidence (block) that *also* differed from the
   catalogue (warn) came out as a mere "worth a glance", because the catalogue
   check runs after the confidence check. One field in the corpus hit it. The
   eval never noticed, because it counts both severities as "sent to a human" -
   the damage was confined to the review screen's idea of what may be posted
   unattended, which is exactly the decision that matters. Severity now only
   ever escalates.

Bugs 1, 4 and 5 are the same bug three times: **a gap in the input turning into
silence instead of a flag.** An empty extraction read as a clean one; a missing
column deleted the row that contained it; a missing unit came back as a field
nobody objected to. That is the failure mode of this entire problem class, and
knowing its shape did not stop me writing it twice more.

Bug 6 is the one worth telling on myself for: the eval that found the others was
structurally blind to it, because it scored "did a human see this field" while
the screen asked "may this be posted unattended".

## Running it without installing Python or Tesseract

Tesseract is a native binary, not a Python package, so "pip install it" is not
enough. The image carries the OCR engine, the Italian language data, the
dependencies and the generated corpus - so this is the whole setup, on a
machine with none of it:

```bash
docker build -t order-intake .
docker run --rm -p 8077:8077 order-intake
```

Then open <http://127.0.0.1:8077>. Ctrl-C stops it. Built and verified on
arm64; the build is ordinary Debian and nothing in it is architecture-specific.

The corpus is generated during the build by `make_samples.py` and then read end
to end by `describe_samples.py`, so a broken pipeline fails the build rather
than shipping.

## Running it from source

**Requirements**

- **Python 3.10 or newer** (the code uses `X | None` annotations)
- **Tesseract**, the OCR engine, which is a native binary and therefore cannot
  come from `pip`:

```bash
brew install tesseract tesseract-lang          # macOS; -lang adds Italian
sudo apt install tesseract-ocr tesseract-ocr-ita   # Debian/Ubuntu
```

Everything else is in `requirements.txt`.

**Setup**

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

.venv/bin/python make_samples.py       # generate the 17-document corpus
.venv/bin/python describe_samples.py   # label them for the review screen
.venv/bin/python evaluate.py           # the report above

.venv/bin/python -m uvicorn app:app --port 8077
```

Then open <http://127.0.0.1:8077>.

`make_samples.py` is required - the corpus is generated, not committed.
`describe_samples.py` is optional; without it the document list falls back to
bare filenames instead of saying what each document contains.

To check a single document without the UI:

```bash
.venv/bin/python checks.py samples/scanned/ord-001.pdf
```

**On macOS** there is also `Order Intake.command`: double-click it and it finds
the environment, frees the port, starts the server and opens the browser.
Closing the window or Ctrl-C stops it, and it quits by itself after 20 minutes
of inactivity so a forgotten window costs nothing (`IDLE_MINUTES=0` disables
that).

**Drop any PDF on the page**, or pick one of the generated samples. The pipeline
decides for itself how to read it: a PDF carrying embedded text is read directly,
character by character with coordinates; one that is only pixels goes through
OCR, and the screen says which happened and why it matters. Then it shows you
only the fields that failed a check, each beside the page it came from with the
value boxed in red.

Two documents worth opening first:

- `scanned/ord-001.pdf` - OCR reads a line total as `41280.00`; the page says
  `11280.00`. Six findings fire from four independent routes. Correct the value
  and the checks re-run: three findings clear, and **three remain**, because a
  whole line is also missing. Fixing the error you were shown does not clear the
  document, which is the behaviour you want.
- `scanned/ord-009.pdf` - 210 lines, 1,175 fields read. 954 are verified
  automatically and **221 need a person**. That ratio is the entire argument.

## Design decisions, and why

**Rules first, and on this corpus rules only.** `structure.py` has two
structurers behind one interface. The rules parser keys on value *shapes* rather
than column labels, so it survives both layouts, costs nothing, and cannot
invent a number. It reaches 79.9% automatic clearing here, so the review screen
does not offer the model at all: using one where rules work would be slower,
cost money per document, and fail more quietly. A toggle inviting that choice is
a trap, so it was removed.

`structure_llm` is kept, annotated, and reachable from code with `ALLOW_LLM=1`.
What it is for is the long tail: point this pipeline at an invoice whose product
codes look like `WEB-01` rather than `BR-B450C-12-6000` and the rules extract
zero lines - tested, and the checks correctly refuse the empty result instead of
passing it. That is the case Duferco actually described, many customers and many
formats, where a parser per format works for the three biggest suppliers and
nothing else. It has never been run against the live API, so every number here
comes from the rules path.

**The model never sees the image.** `structure_llm` is given the OCR *text*, so
it cannot report anything the OCR did not see, and every value it returns is
looked up again in the word list. A value that cannot be located keeps no box and
no confidence, and the grounding check flags it. That is the anti-invention
property, and it is structural rather than a matter of prompting.

**Confidence and boxes are why Tesseract is here** rather than a stronger
end-to-end parser. Modern VLM document parsers read messy layouts better, but
typically return text with no per-word confidence and no coordinates — and
without those you cannot flag an uncertain field or show a reviewer where a value
came from. Classical OCR also fails *loudly*: it produces garbage that looks like
garbage, where a VLM produces a clean, plausible, wrong number. For data entering
an ERP, the loud failure is the safer one.

**A human's confirmation outranks the reader, but not the document.** Once a
person has looked at the page and signed off on a field, the checks that express
*the reader's own doubt* - low confidence, value not locatable on the page - stop
firing for it: a human reading the pixels is simply better evidence than
Tesseract's opinion of them. The consistency checks keep firing. Correcting one
line total re-tests the order total that depended on it, so a correction that is
itself wrong does not quietly pass. Confirming a number is not the same as
vouching for its agreement with the other two hundred.

**Deliberately not here:** a second reader for cross-checking (two independent
readers, flag on disagreement — the obvious next step), and the actual ERP call.
Stopping at the payload is the point: what matters is everything that had to be
true before it is safe to send.

## The paid path is off by default

`structure_llm` spends money on whatever `ANTHROPIC_API_KEY` is in the server
process's environment. On a laptop bound to `127.0.0.1` that is only ever the
person at the keyboard. Exposed on a public address it would be anybody who
ticks the checkbox, so the HTTP route refuses it unless started with
`ALLOW_LLM=1`. Cloning this repository gives you no access to anyone's key:
there is none in it, and the code refuses to read one from a file.

## Limits

- Synthetic documents, generated by `make_samples.py`. Real supplier PDFs are
  worse in ways this corpus does not know about. The customers and VAT numbers
  are deliberate placeholders - invented orders should not carry the name of a
  company that might exist.
- English-only Tesseract when run from source on macOS (`brew install
  tesseract-lang` adds Italian). The Docker image installs `tesseract-ocr-ita`,
  so it does not have this limitation. Numbers and product codes are
  language-neutral either way, which is most of what is checked.
- The review server keeps state in a dict: one user, no persistence.
- The physical weight check assumes the catalogue geometry is correct. It
  verifies the *document* against the master data, not the master data itself.

## Files

```
make_samples.py   generates the order PDFs, degraded scans, and ground truth
ocr.py            PDF -> words with page, box and confidence (embedded or OCR)
structure.py      words -> order; rules structurer and LLM structurer
checks.py         the checking layer; every check lives here
labels.py         Italian labels for fields and findings, for the review screen
evaluate.py       scores against truth, reports escapes and the safety question
describe_samples.py  runs the pipeline over each sample so the UI can label them
Dockerfile        the whole thing, OCR engine included, for machines without it
app.py            FastAPI review UI; upload, page rendering, re-validation
catalogue.json    product master data
customers.json    customer master data
```
