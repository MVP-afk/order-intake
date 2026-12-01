"""Order intake: upload a PDF, read it, review only what is in doubt.

The flow this serves is the real one:

    PDF in -> does it carry embedded text? -> if yes, read it directly
                                           -> if no, run OCR
           -> run every check that needs no ground truth
           -> show the human ONLY the fields that failed a check, each one
              beside the pixels it was read from
           -> a correction re-runs the checks, so fixing one number re-verifies
              the arithmetic that depended on it

The economics of "no mistakes allowed" live on this screen. Re-reading a
200-line order to verify it is slower than typing it again. Confirming the eight
fields that failed a check, each shown next to its place on the page, takes under
a minute - because confirming a value you are shown is a different task from
finding one yourself.

State lives in a dict: fine for a prototype, not for anything else.
Run it with:
    ~/.venvs/order-intake/bin/python -m uvicorn app:app --port 8077
"""

import asyncio
import hashlib
import io
import json
import os
import signal
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, StreamingResponse
import pymupdf
from PIL import ImageDraw
from pydantic import BaseModel

from checks import field_status, iter_fields, run_checks, verdict
from labels import LINE_COLUMNS, explain, field_label
from ocr import RENDER_DPI, read_document, render_page
from structure import Field, structure

ROOT = Path(__file__).resolve().parent
SAMPLES = ROOT / "samples"
UPLOADS = ROOT / "uploads"
UPLOADS.mkdir(exist_ok=True)

# A human who has looked at the page and confirmed a value is better evidence
# than the reader's own uncertainty about it, so these codes stop firing for a
# field once a person has signed off on it. The consistency checks - arithmetic,
# totals, catalogue, physics - deliberately keep firing, because a human
# confirming one number cannot vouch for its agreement with the rest.
READER_CODES = {"not_grounded", "not_in_text", "low_ocr_confidence"}

# Quit on our own after a spell of no requests, so a window left open by
# accident does not leave a server running for days. Set IDLE_MINUTES=0 to
# disable. Nothing is lost by shutting down: sessions are in-memory anyway and
# a reread of the PDF takes seconds.
IDLE_SECONDS = float(os.environ.get("IDLE_MINUTES", "20")) * 60
LAST_SEEN = time.monotonic()


@asynccontextmanager
async def lifespan(_app):
    watcher = asyncio.create_task(_idle_watch()) if IDLE_SECONDS > 0 else None
    yield
    if watcher:
        watcher.cancel()


async def _idle_watch():
    while True:
        await asyncio.sleep(15)
        idle = time.monotonic() - LAST_SEEN
        if idle >= IDLE_SECONDS:
            print("\nNessuna attività da %s minuti: chiusura automatica."
                  % os.environ.get("IDLE_MINUTES", "20"))
            os.kill(os.getpid(), signal.SIGINT)
            return


app = FastAPI(title="Order intake", lifespan=lifespan)
SESSIONS = {}


@app.middleware("http")
async def _touch(request: Request, call_next):
    global LAST_SEEN
    LAST_SEEN = time.monotonic()
    return await call_next(request)


class ProcessRequest(BaseModel):
    path: str
    use_llm: bool = False


class ResolveRequest(BaseModel):
    session: str
    field: str
    action: str  # "accept" | "correct"
    # `str = None` is NOT optional under Pydantic v2: it declares a string whose
    # default happens to be None, so an explicit null in the body fails
    # validation with a 422. The browser sends null whenever the correction box
    # is empty - which is every single "Confermo" - so confirming a field was
    # rejected outright, and FastAPI's validation detail is a list of objects,
    # which the page then rendered as "[object Object]".
    value: str | None = None


# --------------------------------------------------------------------------
# paths
# --------------------------------------------------------------------------

def _resolve(relative):
    """Only ever open something under samples/ or uploads/."""
    relative = (relative or "").lstrip("/")
    if relative.startswith("uploads/"):
        base, rest = UPLOADS, relative[len("uploads/"):]
    else:
        base, rest = SAMPLES, relative
    candidate = (base / rest).resolve()
    if base not in candidate.parents or not candidate.is_file():
        raise HTTPException(404, "documento non trovato")
    return candidate


# --------------------------------------------------------------------------
# reading and checking
# --------------------------------------------------------------------------

def _evaluate(state):
    """(Re-)run the checks over the order currently in this session."""
    findings = [
        f for f in run_checks(state["order"], state["doc"])
        if not (f.code in READER_CODES
                and f.fields
                and all(p in state["verified"] for p in f.fields))
    ]
    state["findings"] = findings
    state["status"] = field_status(state["order"], findings)
    return findings


def _lookup(order, path):
    if path.startswith("header."):
        return order.header.get(path.split(".", 1)[1])
    if path.startswith("lines["):
        index = int(path[len("lines["):path.index("]")])
        name = path.split(".", 1)[1] if "." in path else None
        if name and 0 <= index < len(order.lines):
            return order.lines[index].get(name)
    return None


def _flagged_payload(state):
    order, status = state["order"], state["status"]
    reason_codes = {}
    for finding in state["findings"]:
        for path in finding.fields:
            reason_codes.setdefault(path, []).append(finding.code)

    # code -> data for this field, so the sentence can carry its own numbers
    reason_data = {}
    for finding in state["findings"]:
        for path in finding.fields:
            reason_data.setdefault(path, {})[finding.code] = finding.data or {}

    out = []
    for path, entry in status.items():
        # A field whose findings have all cleared is no longer flagged, but it
        # must not simply vanish: the person wants to see that their decision
        # landed. Anything they have acted on stays in the list, marked done.
        if entry["status"] not in ("flagged", "glance") and path not in state["decisions"]:
            continue
        fld = _lookup(order, path)
        codes = reason_codes.get(path, [])
        out.append({
            "field": path,
            "label": field_label(path),
            "status": entry["status"],
            "explanations": [
                e for e in (explain(c, reason_data.get(path, {}).get(c))
                            for c in dict.fromkeys(codes)) if e
            ],
            "details": entry["reasons"],
            "value": fld.value if fld else None,
            "page": fld.page if fld else 0,
            "has_box": bool(fld and fld.bbox),
            "focus": _focus(state, fld),
            "resolved": state["decisions"].get(path, {}).get("action"),
        })
    # Outstanding blocks first, then outstanding glances, then whatever is done.
    out.sort(key=lambda f: (bool(f["resolved"]), f["status"] != "flagged", f["field"]))
    return out


def _focus(state, fld):
    """Where this value sits down the page, 0 at the top and 1 at the bottom."""
    if not fld or not fld.bbox:
        return None
    heights = state.get("page_heights") or []
    if fld.page >= len(heights) or not heights[fld.page]:
        return None
    return max(0.0, min(1.0, ((fld.bbox[1] + fld.bbox[3]) / 2.0) / heights[fld.page]))


def _table_payload(order, status):
    """What the reader actually extracted, so the clerk can see the order."""
    rows = []
    for i, line in enumerate(order.lines):
        cells = []
        for name in LINE_COLUMNS:
            path = "lines[%d].%s" % (i, name)
            fld = line.get(name)
            cells.append({
                "name": name,
                "value": fld.value if fld else None,
                "status": status.get(path, {}).get("status", "ok"),
                "field": path,
            })
        rows.append(cells)
    return {"columns": [field_label("lines[0].%s" % c).split("· ")[-1] for c in LINE_COLUMNS],
            "rows": rows}


def _state_payload(state):
    order, status = state["order"], state["status"]
    total = sum(1 for _ in iter_fields(order))
    flagged = _flagged_payload(state)
    outstanding = [f for f in flagged if not f["resolved"] and f["status"] == "flagged"]
    return {
        "session": state["id"],
        "document": state["relative"],
        "display_name": state["display_name"],
        "source": state["doc"].source,
        "structurer": order.structurer,
        "pages": state["doc"].page_count,
        "line_count": len(order.lines),
        "fields_total": total,
        "fields_flagged": len(flagged),
        "fields_auto": max(total - len(flagged), 0),
        "verdict": verdict(state["findings"]),
        "flagged": flagged,
        "outstanding": len(outstanding),
        "header": [
            {"field": "header.%s" % name,
             "label": field_label("header.%s" % name),
             "value": fld.value,
             "status": status.get("header.%s" % name, {}).get("status", "ok")}
            for name, fld in order.header.items()
        ],
        "table": _table_payload(order, status),
    }


# --------------------------------------------------------------------------
# endpoints
# --------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
def index():
    return (ROOT / "static" / "index.html").read_text()


# Three documents worth seeing first, in this order. Everything else in the
# dropdown is labelled from samples/index.json, which describe_samples.py writes
# by actually running the pipeline - so the labels say what happens rather than
# repeating the filename.
TOUR = {
    "scanned/ord-001.pdf": "Inizia da qui: l'OCR sbaglia un totale e sei controlli lo fermano",
    "native/ord-005.pdf": "Un ordine pulito: nessun campo da controllare, va in ERP da solo",
    "scanned/ord-009.pdf": "Il caso grosso: 210 righe, centinaia di campi, pochi da guardare",
}


@app.get("/api/documents")
def documents():
    index = {}
    index_file = SAMPLES / "index.json"
    if index_file.is_file():
        index = {row["path"]: row for row in json.loads(index_file.read_text())}

    out = []
    for kind, kind_label in (("native", "PDF digitale"), ("scanned", "scansione")):
        for pdf in sorted((SAMPLES / kind).glob("*.pdf")):
            path = "%s/%s" % (kind, pdf.name)
            row = index.get(path)
            if row:
                label = "%s · %s · %d righe · %s" % (
                    pdf.stem, kind_label, row["true_lines"], row["verdict"])
            else:
                label = "%s · %s" % (pdf.stem, kind_label)
            out.append({
                "path": path,
                "label": label,
                "group": "Consigliati" if path in TOUR else (
                    "Scansioni (serve OCR)" if kind == "scanned" else "PDF digitali"),
                "note": TOUR.get(path, ""),
                "clean": bool(row["clean"]) if row else None,
            })
    for pdf in sorted(UPLOADS.glob("*.pdf")):
        name = pdf.name.split("__", 1)[-1]
        out.append({"path": "uploads/%s" % pdf.name, "label": "%s · caricato" % name,
                    "group": "Caricati da te", "note": "", "clean": None})

    order = {"Consigliati": 0, "Caricati da te": 1, "Scansioni (serve OCR)": 2,
             "PDF digitali": 3}
    out.sort(key=lambda d: (order.get(d["group"], 9), d["path"]))
    return out


MAX_UPLOAD = 25 * 1024 * 1024


@app.post("/api/upload")
async def upload(file: UploadFile = File(...)):
    """Accept any real PDF. No answer key, so no score - only the checks.

    Three gates, because each catches something the others do not: the magic
    bytes reject anything that is not a PDF whatever it is named, the size cap
    is enforced while reading rather than after, and the file is actually opened
    before being accepted. That last one matters: a file starting with "%PDF-"
    and containing nothing else passed the first two gates and then crashed the
    processing step with a 500, which is a truncated download or a corrupt
    export - an ordinary thing to receive, not an attack. Fail at the door with
    a sentence the person can act on.
    """
    chunks, total = [], 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_UPLOAD:
            raise HTTPException(400, "file troppo grande (max 25 MB)")
        chunks.append(chunk)
    blob = b"".join(chunks)

    if blob[:5] != b"%PDF-":
        raise HTTPException(400, "il file non sembra un PDF")

    try:
        probe = pymupdf.open(stream=blob, filetype="pdf")
    except Exception:
        raise HTTPException(400, "il PDF non è leggibile: file corrotto o incompleto")
    try:
        if probe.needs_pass:
            raise HTTPException(400, "il PDF è protetto da password")
        if probe.page_count < 1:
            raise HTTPException(400, "il PDF non contiene pagine")
    finally:
        probe.close()
    safe = "".join(c for c in Path(file.filename or "ordine.pdf").name
                   if c.isalnum() or c in "-_. ").strip() or "ordine.pdf"
    # Name the stored copy after the CONTENT, not at random. A random prefix
    # meant uploading the same file twice left two identical entries in the
    # list, which is pure clutter - and uploading the same document twice is a
    # completely ordinary thing to do. Identical bytes now land on the same
    # path and simply overwrite.
    digest = hashlib.sha256(blob).hexdigest()[:8]
    target = UPLOADS / ("%s__%s" % (digest, safe))
    target.write_bytes(blob)
    return {"path": "uploads/%s" % target.name, "label": "%s — caricato" % safe}


class DiscardRequest(BaseModel):
    path: str


@app.post("/api/discard")
def discard(req: DiscardRequest):
    """Reject a document outright, and delete it if we are holding a copy.

    Not every PDF that arrives is an order. A lease contract has nothing to
    correct - there is no right value for a field that does not exist - so
    "rejected, not posted" has to be an available outcome rather than a row
    that sits in the queue for ever. Only uploads are deleted; the sample
    corpus is left alone, since removing it from the view is enough.
    """
    path = _resolve(req.path)
    deleted = False
    if UPLOADS in path.parents:
        path.unlink(missing_ok=True)
        deleted = True
    for sid in [k for k, v in SESSIONS.items() if v["path"] == path]:
        SESSIONS.pop(sid, None)
    return {"discarded": req.path, "file_deleted": deleted}


@app.post("/api/process")
def process(req: ProcessRequest):
    path = _resolve(req.path)
    if req.use_llm and not os.environ.get("ALLOW_LLM"):
        # The LLM structurer spends money on whoever's key is in this process's
        # environment. On a laptop bound to 127.0.0.1 that is only ever the
        # person at the keyboard. Exposed on a public address it would be
        # anybody who ticks the box, so the paid path is off unless explicitly
        # switched on: ALLOW_LLM=1. A deployment mistake should not be able to
        # bill the author.
        raise HTTPException(
            403,
            "Lo structurer LLM è disattivato. Avvia con ALLOW_LLM=1 e la tua "
            "ANTHROPIC_API_KEY per abilitarlo.",
        )
    try:
        doc = read_document(path)
        order = structure(doc, use_llm=req.use_llm)
    except HTTPException:
        raise
    except Exception as exc:
        # A document can be unreadable for reasons that are nobody's fault.
        # "Internal Server Error" tells the person nothing they can act on.
        raise HTTPException(400, "impossibile leggere il documento: %s" % exc)

    # Pixel height of each page at render resolution, so the review screen can
    # scroll straight to a value instead of making someone hunt for the box.
    with pymupdf.open(path) as probe:
        page_heights = [pg.rect.height * RENDER_DPI / 72.0 for pg in probe]

    session_id = uuid.uuid4().hex[:12]
    state = {
        "id": session_id,
        "page_heights": page_heights,
        "path": path,
        "relative": req.path,
        "display_name": path.name.split("__", 1)[-1],
        "doc": doc,
        "order": order,
        "decisions": {},
        "verified": set(),
    }
    _evaluate(state)
    SESSIONS[session_id] = state
    return _state_payload(state)


@app.get("/api/page")
def page(session: str, field: str | None = None, width: int = 1100):
    """The page with the field in question boxed in red.

    A crop was too little - a reviewer who cannot see the rest of the row cannot
    tell whether the flag is fair. So this returns the whole page, and the review
    screen puts it in a scrollable window positioned on the box, using the
    `focus` value sent with each flagged field. Context and no hunting.
    """
    state = SESSIONS.get(session)
    if state is None:
        raise HTTPException(404, "sessione scaduta: premi Elabora per rileggere il documento")

    fld = _lookup(state["order"], field) if field else None
    page_no = fld.page if fld else 0
    image = render_page(state["path"], page_no)

    if fld and fld.bbox:
        draw = ImageDraw.Draw(image)
        x0, y0, x1, y1 = (int(v) for v in fld.bbox)
        pad = 6
        draw.rectangle([x0 - pad, y0 - pad, x1 + pad, y1 + pad], outline=(200, 40, 30), width=6)

    if image.width > width:
        height = int(image.height * width / image.width)
        image = image.resize((width, height))

    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    buffer.seek(0)
    return StreamingResponse(buffer, media_type="image/png")


def _cast_like(old_value, text):
    text = text.strip()
    if isinstance(old_value, bool) or old_value is None:
        return text
    if isinstance(old_value, int):
        return int(float(text.replace(",", ".")))
    if isinstance(old_value, float):
        return float(text.replace(",", "."))
    return text


@app.post("/api/resolve")
def resolve(req: ResolveRequest):
    """Confirm a value, or correct it - and then check it all over again.

    Re-running the checks is the point. Correcting one line total re-tests the
    order total that depended on it, so a correction that is itself wrong does
    not quietly pass.
    """
    state = SESSIONS.get(req.session)
    if state is None:
        raise HTTPException(404, "sessione scaduta: premi Elabora per rileggere il documento")
    if req.action not in ("accept", "correct"):
        raise HTTPException(400, "azione non valida")
    if req.action == "correct" and not (req.value or "").strip():
        raise HTTPException(400, "serve un valore")

    if req.action == "correct":
        fld = _lookup(state["order"], req.field)
        try:
            if fld is None:
                _insert_field(state["order"], req.field, req.value.strip())
            else:
                fld.value = _cast_like(fld.value, req.value)
                fld.raw = req.value.strip()
                fld.conf = 100.0
        except (ValueError, IndexError):
            raise HTTPException(400, "valore non compatibile con il campo")

    state["verified"].add(req.field)
    state["decisions"][req.field] = {"action": req.action, "value": req.value}
    _evaluate(state)
    return _state_payload(state)


def _insert_field(order, path, text):
    """A field the reader never found, typed in by the human."""
    new = Field(value=text, raw=text, page=0, bbox=None, conf=100.0)
    if path.startswith("header."):
        order.header[path.split(".", 1)[1]] = new
        return
    if path.startswith("lines["):
        index = int(path[len("lines["):path.index("]")])
        name = path.split(".", 1)[1]
        if 0 <= index < len(order.lines):
            order.lines[index][name] = new
            return
    raise ValueError(path)


@app.get("/api/export/{session}")
def export(session: str):
    """What would be sent to the ERP, with the human's corrections applied.

    A real integration would POST this. Stopping at the payload is deliberate:
    the interesting part is everything that had to be true before it is safe to
    send, not the HTTP call.
    """
    state = SESSIONS.get(session)
    if state is None:
        raise HTTPException(404, "sessione scaduta: premi Elabora per rileggere il documento")
    order = state["order"]
    outstanding = [
        path for path, entry in state["status"].items()
        if entry["status"] == "flagged" and path not in state["decisions"]
    ]
    return {
        "ready_to_post": not outstanding,
        "outstanding_blocking_fields": [field_label(p) for p in outstanding],
        "payload": {
            "order_number": _value(order, "header.order_number"),
            "order_date": _value(order, "header.order_date"),
            "customer_vat": _value(order, "header.customer_vat"),
            "lines": [{name: fld.value for name, fld in line.items()} for line in order.lines],
            "_provenance": {
                "document": state["relative"],
                "read_as": state["doc"].source,
                "human_decisions": state["decisions"],
            },
        },
    }


@app.get("/api/export/{session}/send")
def send_to_erp(session: str):
    """Stand-in for the ERP call: hands back exactly what would be POSTed.

    A real integration would send this to the ERP's API. Downloading the same
    bytes instead keeps the demonstration honest - the interesting part is that
    it REFUSES while a blocking field is unresolved, which is the guarantee the
    whole checking layer exists to provide.
    """
    result = export(session)
    if not result["ready_to_post"]:
        raise HTTPException(
            409,
            "Invio rifiutato: %d campi bloccanti ancora aperti (%s)"
            % (len(result["outstanding_blocking_fields"]),
               ", ".join(result["outstanding_blocking_fields"][:4])),
        )
    order_number = result["payload"].get("order_number") or "ordine"
    body = json.dumps(result["payload"], indent=2, ensure_ascii=False)
    return StreamingResponse(
        io.BytesIO(body.encode("utf-8")),
        media_type="application/json",
        headers={"Content-Disposition":
                 'attachment; filename="erp-%s.json"' % order_number},
    )


def _value(order, path):
    fld = _lookup(order, path)
    return fld.value if fld else None


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8077)
