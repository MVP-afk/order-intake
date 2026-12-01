"""Turn a PDF into words, each with a page, a box and a confidence.

Everything downstream works off this one shape, whether the characters were
already in the file or had to be guessed from pixels. The difference is kept in
`source`, because it changes how much the numbers can be trusted:

  embedded  the PDF stores the characters -> reading them is a lookup
  ocr       the page is an image -> every character is an inference

Boxes are in pixel coordinates at RENDER_DPI so the review UI can crop exactly
the region a value came from, for either source.
"""

from dataclasses import dataclass, field
from pathlib import Path

import pymupdf
import pytesseract
from PIL import Image

RENDER_DPI = 300
PDF_POINTS_PER_INCH = 72.0
SCALE = RENDER_DPI / PDF_POINTS_PER_INCH

# Tesseract reports -1 for whitespace boxes and low numbers for junk.
MIN_USABLE_CONF = 0.0


@dataclass
class Word:
    text: str
    conf: float  # 0-100; embedded text is 100 because nothing was guessed
    page: int
    bbox: tuple  # (x0, y0, x1, y1) in pixels at RENDER_DPI


@dataclass
class Document:
    path: Path
    source: str  # "embedded" or "ocr"
    words: list = field(default_factory=list)
    page_count: int = 0

    @property
    def text(self):
        """Flat text, used by the grounding check."""
        return " ".join(w.text for w in self.words)

    def page_text(self, page):
        return " ".join(w.text for w in self.words if w.page == page)

    def lines(self):
        """Group words into visual rows, which is how order tables read.

        Words land on the same row when their vertical centres are close. Simple,
        and good enough for a table whose rows are clearly separated.
        """
        rows = []
        for page in range(self.page_count):
            page_words = sorted(
                (w for w in self.words if w.page == page),
                key=lambda w: ((w.bbox[1] + w.bbox[3]) / 2, w.bbox[0]),
            )
            current, current_mid = [], None
            # Derive the tolerance from the text actually on the page rather than
            # hardcoding it. A fixed value was close to the real row spacing, so
            # the slight rotation on a scan merged neighbouring rows together.
            heights = sorted(w.bbox[3] - w.bbox[1] for w in page_words)
            median_height = heights[len(heights) // 2] if heights else 10.0
            tolerance = median_height * 0.6
            for word in page_words:
                mid = (word.bbox[1] + word.bbox[3]) / 2
                if current_mid is None or abs(mid - current_mid) <= tolerance:
                    current.append(word)
                    current_mid = mid if current_mid is None else (current_mid + mid) / 2
                else:
                    rows.append(sorted(current, key=lambda w: w.bbox[0]))
                    current, current_mid = [word], mid
            if current:
                rows.append(sorted(current, key=lambda w: w.bbox[0]))
        return rows


def has_embedded_text(path):
    doc = pymupdf.open(path)
    try:
        return any(page.get_text().strip() for page in doc)
    finally:
        doc.close()


def render_page(path, page_no, dpi=RENDER_DPI):
    """Used by the review UI to crop the source region of a value."""
    doc = pymupdf.open(path)
    try:
        pix = doc[page_no].get_pixmap(dpi=dpi)
        return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    finally:
        doc.close()


def _read_embedded(path):
    doc = pymupdf.open(path)
    words = []
    try:
        for page_no, page in enumerate(doc):
            for x0, y0, x1, y1, text, *_ in page.get_text("words"):
                words.append(
                    Word(
                        text=text,
                        conf=100.0,
                        page=page_no,
                        bbox=(x0 * SCALE, y0 * SCALE, x1 * SCALE, y1 * SCALE),
                    )
                )
            page_count = doc.page_count
    finally:
        doc.close()
    return words, page_count


def _read_ocr(path, lang="eng"):
    doc = pymupdf.open(path)
    words = []
    try:
        page_count = doc.page_count
        for page_no in range(page_count):
            pix = doc[page_no].get_pixmap(dpi=RENDER_DPI)
            img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            data = pytesseract.image_to_data(
                img, lang=lang, output_type=pytesseract.Output.DICT
            )
            for i, text in enumerate(data["text"]):
                text = text.strip()
                conf = float(data["conf"][i])
                if not text or conf < MIN_USABLE_CONF:
                    continue
                x, y = data["left"][i], data["top"][i]
                words.append(
                    Word(
                        text=text,
                        conf=conf,
                        page=page_no,
                        bbox=(x, y, x + data["width"][i], y + data["height"][i]),
                    )
                )
    finally:
        doc.close()
    return words, page_count


def read_document(path, force_ocr=False):
    path = Path(path)
    if not force_ocr and has_embedded_text(path):
        words, page_count = _read_embedded(path)
        source = "embedded"
    else:
        words, page_count = _read_ocr(path)
        source = "ocr"
    return Document(path=path, source=source, words=words, page_count=page_count)


if __name__ == "__main__":
    import sys

    doc = read_document(sys.argv[1])
    print("%s  source=%s  pages=%d  words=%d" % (doc.path.name, doc.source, doc.page_count, len(doc.words)))
    confs = [w.conf for w in doc.words]
    if confs:
        print("confidence  min=%.0f  mean=%.0f" % (min(confs), sum(confs) / len(confs)))
    for row in doc.lines()[:8]:
        print("  ", " | ".join(w.text for w in row))
