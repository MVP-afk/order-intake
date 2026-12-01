# Design notes and results

Background to [the README](README.md): why it is built this way, what it scores,
and what went wrong on the way.

## The problem as stated

Orders arrive as email, Excel or PDF, some of them hundreds of lines, and get
retyped into an ERP. Two constraints came with it: a human stays in the loop,
and no mistakes are allowed, because the operator guarantees the data and the
orders are then fulfilled.

"No mistakes allowed" cannot mean the reader is perfect, since no reader is. It
has to mean every error is caught before it reaches the ERP. Those are different
engineering problems and only the second is solvable, so the deliverable is not
"the AI reads the documents" but a defensible answer to which fields are safe to
post unattended.

## Checking without a ground truth

At run time there is no correct answer to compare against. There are three
things that are available, and each catches what the others cannot:

| against | catches |
| --- | --- |
| the pixels | a value that does not appear on the page; low reader confidence |
| the document | arithmetic that does not reconcile; a dropped or duplicated row |
| master data | an unknown product or customer; a weight the geometry contradicts |

The declared total is the most valuable of these. It is a checksum over the
whole table: when it reconciles, hundreds of line items have been verified by
one sum. That is what makes a 200-line order affordable to review, because
nobody re-reads the order. They confirm the handful of fields that failed.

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
downstream can detect. A false alarm costs a reviewer a few seconds; an escape
puts a wrong number into fulfilment. The per-field table in the `evaluate.py`
output says which field types clear the bar and which always need a person, and
that table is the thing to take to whoever owns the process.

## The four escapes

All four are the same row, line 114 of the 210-line scan:

```
read    BR-B450C-25-12000   qty 20   @ 58.70   = 1174.00
truth   BR-B450C-10-6000    qty 25   @  4.72   =  118.00
```

Every check passed, and correctly. The product exists in the catalogue, 58.70 is
exactly its catalogue price, and 20 x 58.70 really is 1174.00. Row grouping on a
degraded scan assembled values from neighbouring rows into a line that is
internally consistent and simply not the one on the page.

That is the limit of the whole approach: every check here tests consistency, so
a consistent wrong row is invisible to all of them. Checking harder in the same
direction cannot find it.

The document was still refused, with 211 blocking findings, so nothing wrong
would have been posted. But the refusal comes from other errors, and the
order-total check flags the header field rather than these four, so a reviewer
working through the flagged fields would never be shown line 114.

The fix is a second independent reader. Two readers assembling rows from a
smudged scan do not produce the same wrong row, and the disagreement is the
signal. That is why it is first on the list below rather than a nice-to-have.

## Bugs the evaluation found

All six came from running it rather than reading it.

1. **An empty extraction read as a clean one.** One scan lost its rows, so every
   arithmetic check had nothing to compare and returned clean, and the document
   was cleared for posting. An order that silently becomes empty is worse than
   one read wrong: the goods are never made and nobody is told.
2. **A tolerance that was almost right.** Row grouping used a hardcoded 39px
   against 49px row spacing, so the slight rotation on a scan merged whole
   tables away. Now derived from the median word height on the page.
3. **Flags on absent fields were dropped.** The status map was built only from
   fields that existed, so a finding about a missing VAT had nowhere to attach
   and the field looked unreviewed.
4. **The parser discarded rows over a missing column.** A line item was only
   recognised if the row began with a position number and contained a unit.
   Five of seven scans had lost the thin "Pos" column, so they produced zero
   lines while the OCR had read the codes, quantities and prices correctly.
   Both fields are now optional for recognition; the checks report their
   absence instead.
5. **Fixing that opened a new hole the same way.** With the unit optional, a row
   whose unit OCR had dropped came back looking complete and unflagged, and
   escapes jumped from 4 to 63. A quantity with no unit is 300 of nothing.
   `check_line_fields_present` closed it.
6. **A warning could overwrite a block.** Severity was assigned outright, so a
   unit price read at 51% confidence that was also off-catalogue came out as a
   glance rather than a block. Severity now only escalates.

Bugs 1, 4 and 5 are the same mistake three times: a gap in the input turning
into silence instead of a flag. Bug 6 the evaluation could not see at all, since
it scores "did a human see this field" while the review screen asks "may this be
posted unattended".

## Why rules and not a model

`structure.py` has two parsers behind one interface. The rules parser keys on
value shapes rather than column labels, so it handles both layouts in the
corpus, costs nothing, and cannot invent a number. It reaches 79.9% here, which
is why the UI does not offer the model at all: using one where rules work would
be slower, cost money per document, and fail more quietly.

`structure_llm` stays for the case it is actually for. Point this pipeline at an
invoice whose product codes look like `WEB-01` and the rules extract zero lines,
and the checks correctly refuse the empty result. That is the long tail of
unfamiliar formats, where writing a parser per customer works for the three
biggest suppliers and nothing else. It has never been run against the live API,
so every number above comes from the rules path.

Two properties make a model safe to swap in. It is given the OCR text and never
the image, so it cannot report anything the OCR did not see. And every value it
returns is looked up again in the word list, so anything that cannot be located
keeps no box and gets flagged. A hallucinated number has nowhere to attach.

## Other decisions

**Tesseract rather than a stronger parser,** because it returns per-word
confidence and coordinates. Without those you cannot flag an uncertain field or
show a reviewer where a value came from. It also fails loudly: garbage that
looks like garbage, where a VLM returns a clean, plausible, wrong number. For
data entering an ERP the loud failure is the safer one.

**Confirming a field outranks the reader, not the document.** Confirming
silences low confidence and ungrounded values for that field, because a human
looking at the page beats Tesseract's opinion of it. It does not silence the
arithmetic: correcting one line total re-tests the order total that depended on
it, so a correction that is itself wrong does not quietly pass.

**Rejecting a document is a first-class outcome.** A lease contract has no
correct value for an order number, because the field does not exist, so there is
nothing a reviewer could type. Without a discard action the queue would be
permanently blocked by documents that were never postable.

**Stopping at the payload is deliberate.** The send button downloads what would
be POSTed and refuses while a blocking field is open. What matters is everything
that had to be true before it is safe to send, not the HTTP call.

## What is missing

- A second independent reader, flagging disagreement between the two. The
  obvious next step and not built.
- The real ERP integration.
- Any test of the review UI. The checking layer is covered by the evaluation;
  the interface was covered by nothing, and six interaction bugs turned up by
  clicking through it that every endpoint test had passed.
