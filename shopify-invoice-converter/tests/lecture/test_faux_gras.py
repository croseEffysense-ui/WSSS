"""Faux gras : caractères imprimés 2 fois, décalés d'une fraction de point (facture VPM V2). Ils doivent être lus une
seule fois partout (positions des mots ET texte), sans jamais retirer deux lettres identiques qui se suivent (« ll »)."""
from converter.analysis import analyze
from converter.pdf_parser import dedupe_chars
from converter.table_parser import extract_pages, pages_text

BOLD_DX = 0.38  # décalage mesuré sur la facture VPM V2


def make_pdf(draws: list[tuple[str, float, float, bool]]) -> bytes:
    """PDF texte minimal (Helvetica 9 pt) : (texte, x, y depuis le haut, gras simulé = dessiné 2 fois)."""
    ops = []
    for text, x, top, bold in draws:
        for dx in ((0.0, BOLD_DX) if bold else (0.0,)):
            ops.append(f"BT /F1 9 Tf 1 0 0 1 {x + dx:.2f} {800 - top:.2f} Tm ({text}) Tj ET")
    stream = "\n".join(ops).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for n, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return out


INVOICE = [
    ("SKU", 40, 100, True), ("Description", 120, 100, True), ("Qty", 400, 100, True), ("Price", 450, 100, True),
    ("Total", 510, 100, True),
    ("F11000", 40, 120, True), ("1 PM - Black", 120, 120, True), ("13", 400, 120, True), ("702.00", 510, 120, True),
    ("F11000400", 40, 140, False), ("Hello ball 1 PM", 120, 140, False), ("1", 400, 140, False),
    ("54.00", 450, 140, False), ("54.00", 510, 140, False),
    ("Total units: 13", 400, 200, True), ("Subtotal (EUR): 702.00", 400, 215, True),
]


def test_dedupe_chars_removes_fake_bold_only():
    def ch(text, x, width=5.0, top=10.0):
        return {"text": text, "x0": x, "x1": x + width, "top": top, "fontname": "F", "size": 9}
    chars = [ch("S", 10), ch("S", 10 + BOLD_DX), ch("l", 30, width=2.0), ch("l", 32, width=2.0), ch("l", 32.3, width=2.0)]
    kept, bold = dedupe_chars(chars)
    assert [(c["text"], c["x0"]) for c in kept] == [("S", 10), ("l", 30), ("l", 32)]  # « ll » légitime gardé
    assert bold == {id(chars[0]), id(chars[3])}


def test_fake_bold_pdf_is_read_once_everywhere():
    pdf = make_pdf(INVOICE)
    stats: dict = {}
    pages = extract_pages(pdf, stats)
    assert stats["fake_bold"] > 0
    text = pages_text(pages)
    assert "SSKKUU" not in text and "1133" not in text
    header = pages[0][0]
    assert [w.text for w in header.words] == ["SKU", "Description", "Qty", "Price", "Total"]
    assert all(w.bold for w in header.words)
    article = next(ln for ln in pages[0] if ln.words[0].text == "F11000400")
    assert not any(w.bold for w in article.words) and "Hello" in article.text and "ball" in article.text

    a = analyze(pdf)
    assert a.text_source.startswith("pdfplumber") and "Total units:Total units:" not in a.text
    assert a.declared_units == 13  # et non 1313
    assert any(n.startswith("Faux gras") for n in a.notes)


def test_pdf_without_fake_bold_is_unchanged():
    pdf = make_pdf([(t, x, y, False) for t, x, y, _ in INVOICE])
    stats: dict = {}
    pages = extract_pages(pdf, stats)
    assert stats["fake_bold"] == 0 and not any(w.bold for ln in pages[0] for w in ln.words)
    a = analyze(pdf)
    assert a.text_source.startswith("pypdf") and a.declared_units == 13
