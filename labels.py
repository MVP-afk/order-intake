"""Italian labels for the review screen.

The checks produce field paths like `lines[7].line_total_eur` and messages like
"read at 45% confidence (threshold 70%)". Those are correct and useless: the
person reviewing an order is a clerk, not the author of checks.py. This module
is the translation layer, and it is deliberately separate so that the checks can
keep speaking in precise technical terms while the screen speaks Italian.

Each finding code gets a plain sentence saying what the machine noticed, and the
original technical message is still shown underneath as the detail - because a
reviewer who distrusts the explanation should be able to see exactly what fired.
"""

FIELD_LABELS = {
    # testata
    "order_number": "Numero ordine",
    "order_date": "Data ordine",
    "customer_vat": "Partita IVA cliente",
    "declared_line_count": "Numero righe dichiarato",
    "declared_weight_kg": "Peso dichiarato (kg)",
    "declared_total_eur": "Totale dichiarato (EUR)",
    # riga
    "line_no": "N. riga",
    "product_code": "Codice prodotto",
    "description": "Descrizione",
    "quantity": "Quantità",
    "unit": "Unità",
    "unit_price_eur": "Prezzo unitario (EUR)",
    "line_total_eur": "Totale riga (EUR)",
}

LINE_COLUMNS = [
    "line_no", "product_code", "description",
    "quantity", "unit", "unit_price_eur", "line_total_eur",
]

# What the machine noticed, in a sentence a clerk can act on.
CODE_EXPLANATIONS = {
    # against the pixels
    "not_grounded":
        "Questo valore non è stato individuato sulla pagina: il lettore lo ha "
        "prodotto, non letto. Da verificare sempre a mano.",
    "not_in_text":
        "I caratteri letti non compaiono nel testo della pagina.",
    "low_ocr_confidence":
        "L'OCR ha letto questo valore con affidabilità {conf}%, sotto la soglia "
        "del {threshold}%. Confrontalo con l'immagine a destra.",
    # the document against itself
    "no_lines_extracted":
        "Nessuna riga è stata estratta dal documento. Un ordine vuoto è più "
        "pericoloso di un ordine letto male: la merce non verrebbe prodotta e "
        "nessuno se ne accorgerebbe.",
    "no_crosscheck_available":
        "Il documento non dichiara né il totale né il numero di righe: non "
        "esiste modo di verificare l'estrazione dall'interno del documento.",
    "line_total_mismatch":
        "{quantity} × {unit_price} fa {expected}, ma il documento indica "
        "{actual}. Uno dei tre numeri è sbagliato.",
    "order_total_mismatch":
        "Le {lines} righe sommano a {summed}, ma il documento dichiara "
        "{declared}: differenza di {difference}.",
    "line_count_mismatch":
        "Estratte {found} righe, il documento ne dichiara {declared}: "
        "probabilmente ne manca una.",
    "line_numbering_gap":
        "La numerazione delle righe salta: una riga potrebbe essere stata persa.",
    "no_declared_total":
        "Il documento non dichiara un totale, quindi manca un controllo.",
    "no_declared_line_count":
        "Il documento non dichiara il numero di righe, quindi manca un controllo.",
    "no_declared_weight":
        "Il documento non dichiara il peso, quindi manca un controllo.",
    # against master data
    "unknown_product":
        "Codice prodotto non presente in catalogo.",
    "unknown_customer":
        "Partita IVA non presente nell'anagrafica clienti.",
    "price_off_catalogue":
        "L'ordine indica {quoted}, il catalogo riporta {listed} per {code}. "
        "Può essere un prezzo negoziato, ma vale un'occhiata.",
    "weight_mismatch":
        "La geometria delle barre dà {computed} kg, il documento dichiara "
        "{declared} kg: {drift}% di scarto.",
    # formats and presence
    "bad_date_format": "La data non è in un formato valido.",
    "bad_vat_format": "La partita IVA non è in un formato valido.",
    "bad_quantity": "La quantità non è un numero valido o non è positiva.",
    "bad_unit": "Unità di misura non riconosciuta.",
    "missing_required_field":
        "Campo obbligatorio non trovato nel documento: senza questo l'ordine "
        "non può essere registrato.",
    "missing_header_field":
        "Campo di testata non trovato nel documento.",
}


def field_label(path):
    """`lines[7].line_total_eur` -> `Riga 8 · Totale riga (EUR)`."""
    if path.startswith("header."):
        name = path.split(".", 1)[1]
        return FIELD_LABELS.get(name, name)
    if path.startswith("lines["):
        index = int(path[len("lines["):path.index("]")])
        name = path.split(".", 1)[1] if "." in path else ""
        return "Riga %d · %s" % (index + 1, FIELD_LABELS.get(name, name))
    return path


def explain(code, data=None):
    """The sentence for this finding, with its own numbers in it where we have them.

    A template whose data is missing must still produce something readable
    rather than a KeyError or a raw brace, so a failed format falls back to the
    template with the placeholders stripped.
    """
    template = CODE_EXPLANATIONS.get(code, "")
    if not template or "{" not in template:
        return template
    return template.format_map(_Missing(data or {}))


class _Missing(dict):
    """Any placeholder we have no number for prints as a dash, not a KeyError."""

    def __missing__(self, key):
        return "—"
