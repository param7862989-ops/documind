"""Facts in a document must survive extraction and chunking unchanged."""
import io
import shutil
import uuid
from unittest.mock import patch

import docx
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.main import app
from app.services.chunker import DocumentChunker
from app.services.embeddings import EmbeddingService
from app.services.extractor import DocumentExtractor
from app.services.text_cleaner import clean_text

client = TestClient(app)
extract = DocumentExtractor.extract_text_from_file


def make_docx(build) -> bytes:
    document, buf = docx.Document(), io.BytesIO()
    build(document)
    document.save(buf)
    return buf.getvalue()


def make_pdf(*page_texts: str) -> bytes:
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(page_texts)))
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(page_texts)} >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, text in enumerate(page_texts):
        stream = f"BT /F1 12 Tf 72 700 Td ({text}) Tj ET"
        objects.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>"
        )
        objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
    out, offsets = "%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n" + "".join(f"{o:010d} 00000 n \n" for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF"
    return out.encode()


def make_image(text: str) -> bytes:
    small = Image.new("RGB", (160, 30), "white")
    ImageDraw.Draw(small).text((10, 10), text, fill="black")
    buf = io.BytesIO()
    small.resize((960, 180)).save(buf, format="PNG")
    return buf.getvalue()


def chunk(text, section_title=None):
    return DocumentChunker().chunk_pages([{"text": text, "section_title": section_title, "page_number": 1}], "d")


def upload(name, content):
    """Uploads as a new user. Returns (auth headers, document id, status after processing)."""
    res = client.post("/api/v1/auth/register", json={"email": f"{uuid.uuid4().hex}@example.com", "password": "Passw0rd!x"})
    headers = {"Authorization": f"Bearer {res.json()['access_token']}"}
    doc = client.post("/api/v1/documents/upload", headers=headers, files={"file": (name, content)}).json()
    return headers, doc["id"], client.get(f"/api/v1/documents/{doc['id']}/status", headers=headers).json()


def test_hyphenated_words_are_rejoined_but_number_ranges_are_not():
    cleaned = clean_text("confiden-\ntiality for 2024-\n2026 at 10-\n20 percent")
    assert "confidentiality" in cleaned
    assert "20242026" not in cleaned
    assert "1020" not in cleaned


def test_docx_keeps_every_line():
    lines = ["Master Agreement", "Total fee: $50,000", "Due date: 1 March 2027", "This is a full sentence.", "Signed by J. Doe"]
    pages, _ = extract(make_docx(lambda d: [d.add_paragraph(line) for line in lines]), "a.docx")
    text = "\n".join(p["text"] for p in pages)
    assert [line for line in lines if line not in text] == []


def test_docx_sections_follow_real_headings():
    def build(d):
        d.add_heading("Agreement", level=1)
        d.add_heading("Payment", level=2)
        d.add_paragraph("Net 30 days")
        d.add_heading("Termination", level=2)
        d.add_paragraph("Sixty days notice.")

    pages, _ = extract(make_docx(build), "a.docx")
    assert [p["section_title"] for p in pages] == ["Payment", "Termination"]
    assert "Agreement" in pages[0]["text"] and "Net 30 days" in pages[0]["text"]
    assert "Termination" in pages[1]["text"]


def test_docx_heading_longer_than_the_database_column_is_shortened():
    pages, _ = extract(make_docx(lambda d: (d.add_heading("H" * 400, level=1), d.add_paragraph("Body."))), "a.docx")
    assert len(pages[0]["section_title"]) <= 255
    assert "H" * 400 in pages[0]["text"]


def test_docx_table_values_stay_in_their_column():
    def build(d):
        table = d.add_table(rows=2, cols=3)
        for row, values in enumerate([("Item", "Discount", "Price"), ("Support", "", "$900")]):
            for col, value in enumerate(values):
                table.cell(row, col).text = value

    pages, _ = extract(make_docx(build), "a.docx")
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in pages[0]["text"].splitlines()]
    assert rows[1] == ["Support", "", "$900"]


def test_pdf_pages_are_not_duplicated_when_the_first_reader_fails_halfway():
    import pdfplumber.page
    original = pdfplumber.page.Page.extract_text

    def fails_on_page_two(self, *args, **kwargs):
        if self.page_number == 2:
            raise ValueError("broken page")
        return original(self, *args, **kwargs)

    with patch("pdfplumber.page.Page.extract_text", fails_on_page_two):
        pages, total = extract(make_pdf("First page with enough text", "Second page with enough text"), "a.pdf")
    assert total == 2
    assert [p["page_number"] for p in pages] == [1, 2]


def test_chunk_is_labelled_with_the_section_its_text_comes_from():
    payment = "Invoices are due within thirty days of receipt. " * 12
    termination = "Either party may end this agreement with notice. " * 12
    chunks = chunk(f"Payment\n\n{payment}\n\nTermination\n\n{termination}")
    for c in chunks:
        if "Invoices" in c["text_content"]:
            assert "Payment" in c["section_title"]
        if "Either party" in c["text_content"]:
            assert "Termination" in c["section_title"]
        if "Either party" not in c["text_content"]:
            assert c["section_title"] == "Payment"


def test_short_lines_are_not_mistaken_for_section_titles():
    chunks = chunk("Payment\n\nInvoices are due in thirty days.\n\nTotal $50,000\n\nJ. Doe")
    assert {c["section_title"] for c in chunks} == {"Payment"}


@pytest.mark.parametrize("text", [
    "x" * 20_000,
    "word " * 4_000,
    "| a | b |\n" * 2_000,
    "条款规定付款期限为三十天。" * 1_500,
], ids=["no-breaks", "no-sentences", "table", "chinese"])
def test_text_without_sentence_breaks_is_still_split(text):
    chunks = chunk(text)
    assert max(len(c["text_content"]) for c in chunks) <= 800
    assert len(chunks) >= len(text) // 800


def test_splitting_long_text_loses_nothing():
    words = [f"w{i}" for i in range(3_000)]
    found = set(" ".join(c["text_content"] for c in chunk(" ".join(words))).split())
    assert set(words) <= found


def test_embeddings_are_requested_in_batches():
    service, sizes = EmbeddingService(), []
    real = service.provider.get_embeddings
    with patch.object(service.provider, "get_embeddings", side_effect=lambda t: sizes.append(len(t)) or real(t)):
        assert len(service.get_embeddings([f"text {i}" for i in range(250)])) == 250
    assert sizes == [100, 100, 50]


def test_document_without_text_fails_with_a_reason():
    _, _, status = upload("blank.txt", b"   \n\n  ")
    assert status["status"] == "FAILED"
    assert "No readable text" in status["error_message"]


def test_image_text_is_stored():
    with patch("pytesseract.image_to_string", return_value="Invoice total $420"):
        headers, doc_id, status = upload("scan.png", make_image("x"))
    assert status["status"] == "READY"
    chunks = client.get(f"/api/v1/documents/{doc_id}/chunks", headers=headers).json()
    assert chunks[0]["text_content"] == "Invoice total $420"


@pytest.mark.parametrize("ocr", [{"return_value": ""}, {"side_effect": RuntimeError("tesseract is not installed")}])
def test_unreadable_image_fails_instead_of_storing_the_error_as_content(ocr):
    with patch("pytesseract.image_to_string", **ocr):
        headers, doc_id, status = upload("scan.png", make_image("x"))
    assert status["status"] == "FAILED"
    assert client.get(f"/api/v1/documents/{doc_id}/chunks", headers=headers).json() == []


@pytest.mark.skipif(not shutil.which("tesseract"), reason="tesseract is not installed")
def test_real_ocr_reads_an_image():
    pages, _ = extract(make_image("INVOICE TOTAL 420"), "scan.png")
    assert "420" in pages[0]["text"]


def test_legacy_doc_files_are_refused_at_upload():
    res = client.post("/api/v1/auth/register", json={"email": f"{uuid.uuid4().hex}@example.com", "password": "Passw0rd!x"})
    headers = {"Authorization": f"Bearer {res.json()['access_token']}"}
    legacy = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 100
    assert client.post("/api/v1/documents/upload", headers=headers, files={"file": ("old.doc", legacy)}).status_code == 400


def test_reprocess_script_rebuilds_stored_documents():
    from app.core.database import SessionLocal
    from app.models.document import DocumentChunk
    from scripts.reprocess_documents import main

    headers, doc_id, _ = upload("terms.txt", b"Payment is due in thirty days.")
    with SessionLocal() as db:
        db.query(DocumentChunk).filter(DocumentChunk.document_id == doc_id).update({"text_content": "outdated"})
        db.commit()
    main()
    chunks = client.get(f"/api/v1/documents/{doc_id}/chunks", headers=headers).json()
    assert [c["text_content"] for c in chunks] == ["Payment is due in thirty days."]


def test_heading_stays_in_the_same_chunk_as_its_text():
    filler = "Invoices are due within thirty days of receipt. " * 15
    chunks = chunk(f"Payment\n\n{filler}\n\nTermination\n\n{'Either party may end this agreement. ' * 10}")
    assert all("Either party" in c["text_content"] for c in chunks if "Termination" in c["text_content"])
