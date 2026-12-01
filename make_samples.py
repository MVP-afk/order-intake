"""Generate synthetic steel-bar order PDFs plus the ground truth for each one.

Two kinds of output:
  native/   text is embedded in the PDF, so extraction is a lookup
  scanned/  the page is rendered to an image and degraded, so OCR has to guess

The ground truth is written next to each PDF so evaluate.py can score the
pipeline without anyone reading a document by hand.
"""

import json
import math
import random
from pathlib import Path

import fitz  # pymupdf, used to render a page to an image
from PIL import Image, ImageFilter
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parent
SAMPLES = ROOT / "samples"
TRUTH = ROOT / "truth"
CATALOGUE = json.loads((ROOT / "catalogue.json").read_text())
PRODUCTS = CATALOGUE["products"]
DENSITY = CATALOGUE["density_kg_m3"]

# Deliberately unmistakable placeholders. An earlier version used plausible
# company names with correctly formed VAT numbers, which is fine on a laptop and
# not fine in a public repository: it is invented order data attached to
# businesses that may actually exist. The VAT numbers still satisfy the real
# format rules, because the format check has to have something to check.
CUSTOMERS = [
    ("Edilizia Esempio S.p.A.", "Via Esempio 1, 20100 Milano", "IT00000000101"),
    ("Costruzioni Demo S.r.l.", "Via Campione 2, 38100 Trento", "IT00000000202"),
    ("Ferrotecnica Fittizia S.r.l.", "Z.I. Lotto 0, 70100 Bari", "IT00000000303"),
    ("Beton Esempio SA", "Via Modello 3, 6900 Lugano", "CHE000000404"),
]


def unit_weight_kg(product):
    """Mass of one bar from its geometry. The physical check recomputes this."""
    radius_m = (product["diameter_mm"] / 1000.0) / 2.0
    length_m = product["length_mm"] / 1000.0
    return math.pi * radius_m**2 * length_m * DENSITY


def build_order(order_no, n_lines, rng):
    customer, address, vat = rng.choice(CUSTOMERS)
    lines = []
    for i in range(n_lines):
        product = rng.choice(PRODUCTS)
        quantity = rng.choice([20, 25, 40, 50, 60, 75, 100, 120, 150, 200, 250, 300])
        unit_price = product["unit_price_eur"]
        lines.append(
            {
                "line_no": i + 1,
                "product_code": product["code"],
                "description": product["description"],
                "diameter_mm": product["diameter_mm"],
                "length_mm": product["length_mm"],
                "grade": product["grade"],
                "quantity": quantity,
                "unit": "pcs",
                "unit_price_eur": round(unit_price, 2),
                "line_total_eur": round(quantity * unit_price, 2),
                "_unit_weight_kg": unit_weight_kg(product),
            }
        )

    declared_total = round(sum(l["line_total_eur"] for l in lines), 2)
    declared_weight = round(sum(l["quantity"] * l["_unit_weight_kg"] for l in lines), 1)

    return {
        "order_number": order_no,
        "customer_name": customer,
        "customer_address": address,
        "customer_vat": vat,
        "order_date": "2026-11-%02d" % rng.randint(3, 27),
        "currency": "EUR",
        "declared_line_count": len(lines),
        "declared_total_eur": declared_total,
        "declared_weight_kg": declared_weight,
        "lines": [{k: v for k, v in l.items() if not k.startswith("_")} for l in lines],
    }


def draw_pdf(order, path, layout="a"):
    """Two layouts so the pipeline is not tuned to a single supplier's template."""
    c = canvas.Canvas(str(path), pagesize=A4)
    width, height = A4
    y = height - 25 * mm

    if layout == "a":
        c.setFont("Helvetica-Bold", 15)
        c.drawString(20 * mm, y, "ORDINE DI ACQUISTO")
        c.setFont("Helvetica", 9)
        y -= 9 * mm
        c.drawString(20 * mm, y, "Ordine n. %s" % order["order_number"])
        c.drawString(90 * mm, y, "Data: %s" % order["order_date"])
        y -= 5 * mm
        c.drawString(20 * mm, y, order["customer_name"])
        y -= 4.5 * mm
        c.drawString(20 * mm, y, order["customer_address"])
        y -= 4.5 * mm
        c.drawString(20 * mm, y, "P.IVA %s" % order["customer_vat"])
        headers = ["Pos", "Codice", "Descrizione", "Qta", "UM", "Prezzo", "Totale"]
        cols = [20, 32, 62, 128, 143, 155, 175]
    else:
        c.setFont("Helvetica-Bold", 13)
        c.drawString(20 * mm, y, "%s - RICHIESTA FORNITURA" % order["customer_name"])
        c.setFont("Helvetica", 9)
        y -= 7 * mm
        c.drawString(20 * mm, y, "%s | P.IVA %s" % (order["customer_address"], order["customer_vat"]))
        y -= 5 * mm
        c.drawString(20 * mm, y, "Rif. ordine: %s    del %s" % (order["order_number"], order["order_date"]))
        headers = ["N.", "Articolo", "Denominazione", "Pezzi", "Unita", "EUR/pz", "Importo"]
        cols = [20, 30, 58, 126, 141, 154, 174]

    y -= 10 * mm
    c.setFont("Helvetica-Bold", 8)
    for header, x in zip(headers, cols):
        c.drawString(x * mm, y, header)
    y -= 1.5 * mm
    c.line(20 * mm, y, 192 * mm, y)
    y -= 4.5 * mm

    c.setFont("Helvetica", 7.5)
    for line in order["lines"]:
        if y < 30 * mm:  # new page, repeat the header row
            c.showPage()
            y = height - 25 * mm
            c.setFont("Helvetica-Bold", 8)
            for header, x in zip(headers, cols):
                c.drawString(x * mm, y, header)
            y -= 1.5 * mm
            c.line(20 * mm, y, 192 * mm, y)
            y -= 4.5 * mm
            c.setFont("Helvetica", 7.5)
        values = [
            str(line["line_no"]),
            line["product_code"],
            line["description"],
            str(line["quantity"]),
            line["unit"],
            "%.2f" % line["unit_price_eur"],
            "%.2f" % line["line_total_eur"],
        ]
        for value, x in zip(values, cols):
            c.drawString(x * mm, y, value)
        y -= 4.2 * mm

    y -= 3 * mm
    c.line(120 * mm, y, 192 * mm, y)
    y -= 5 * mm
    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(120 * mm, y, "Righe: %d" % order["declared_line_count"])
    y -= 4.5 * mm
    c.drawString(120 * mm, y, "Peso totale: %.1f kg" % order["declared_weight_kg"])
    y -= 4.5 * mm
    c.drawString(120 * mm, y, "Totale ordine: %.2f EUR" % order["declared_total_eur"])
    c.save()


def degrade_to_scan(src_pdf, dst_pdf, rng, dpi=170):
    """Render each page to an image, rough it up, and rebuild an image-only PDF.

    The result has no embedded text at all, which is the whole point: the only
    way back to the numbers is OCR, and OCR will make mistakes we have to catch.
    """
    doc = fitz.open(src_pdf)
    images = []
    for page in doc:
        pix = page.get_pixmap(dpi=dpi)
        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        img = img.rotate(rng.uniform(-0.8, 0.8), expand=True, fillcolor=(255, 255, 255))
        img = img.filter(ImageFilter.GaussianBlur(rng.uniform(0.3, 0.7)))
        # Photocopier-style speckle.
        pixels = img.load()
        for _ in range(int(img.width * img.height * 0.0015)):
            x = rng.randrange(img.width)
            y = rng.randrange(img.height)
            shade = rng.randrange(90, 190)
            pixels[x, y] = (shade, shade, shade)
        images.append(img.convert("L"))
    doc.close()

    images[0].save(dst_pdf, "PDF", save_all=True, append_images=images[1:], resolution=dpi)


def main():
    rng = random.Random(20261123)
    (SAMPLES / "native").mkdir(parents=True, exist_ok=True)
    (SAMPLES / "scanned").mkdir(parents=True, exist_ok=True)
    TRUTH.mkdir(exist_ok=True)

    # name, number of lines, layout, also produce a scanned copy
    spec = [
        ("ord-001", 6, "a", True),
        ("ord-002", 9, "b", True),
        ("ord-003", 14, "a", True),
        ("ord-004", 11, "b", True),
        ("ord-005", 22, "a", True),
        ("ord-006", 31, "b", True),
        ("ord-007", 4, "a", False),
        ("ord-008", 17, "b", False),
        ("ord-009", 210, "a", True),   # the long one
        ("ord-010", 140, "b", False),
    ]

    for name, n_lines, layout, make_scan in spec:
        order = build_order("PO-2026-%s" % name.split("-")[1], n_lines, rng)
        native = SAMPLES / "native" / ("%s.pdf" % name)
        draw_pdf(order, native, layout=layout)
        (TRUTH / ("%s.json" % name)).write_text(json.dumps(order, indent=2, ensure_ascii=False))
        note = ""
        if make_scan:
            degrade_to_scan(native, SAMPLES / "scanned" / ("%s.pdf" % name), rng)
            note = " + scanned"
        print("%s  %3d lines  layout %s%s" % (name, n_lines, layout, note))

    print("\n%d native, %d scanned, truth in truth/" % (
        len(list((SAMPLES / "native").glob("*.pdf"))),
        len(list((SAMPLES / "scanned").glob("*.pdf"))),
    ))


if __name__ == "__main__":
    main()
