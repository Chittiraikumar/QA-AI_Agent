"""Extract text from attachments in code. Images use local OCR when Tesseract exists; there is no LLM call."""
import csv
import io
import json
import os

TEXT_EXT = {".txt", ".md", ".csv", ".json", ".log", ".xml", ".yaml", ".yml", ".html", ".htm", ".sql"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff"}


def extract_text(filename: str, data: bytes) -> tuple[str, str]:
    """Return (text, status). status: ok | empty | unsupported | ocr_unavailable | error:<reason>."""
    ext = os.path.splitext(filename.lower())[1]
    try:
        if ext in TEXT_EXT:
            text = data.decode("utf-8", errors="replace")
            if ext == ".json":
                try:
                    text = json.dumps(json.loads(text), indent=1)[:200000]
                except ValueError:
                    pass
            elif ext == ".csv":
                rows = list(csv.reader(io.StringIO(text)))
                text = "\n".join(" | ".join(r) for r in rows[:500])
            return _done(text)
        if ext == ".pdf":
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(data))
            return _done("\n\n".join((p.extract_text() or "") for p in reader.pages))
        if ext == ".docx":
            import docx
            d = docx.Document(io.BytesIO(data))
            parts = [p.text for p in d.paragraphs]
            for t in d.tables:
                for row in t.rows:
                    parts.append(" | ".join(c.text.strip() for c in row.cells))
            return _done("\n".join(parts))
        if ext in (".xlsx", ".xlsm"):
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
            parts = []
            for ws in wb.worksheets:
                parts.append(f"## sheet: {ws.title}")
                for i, row in enumerate(ws.iter_rows(values_only=True)):
                    if i >= 500:
                        parts.append("... (truncated)")
                        break
                    parts.append(" | ".join("" if c is None else str(c) for c in row))
            return _done("\n".join(parts))
        if ext == ".pptx":
            from pptx import Presentation
            prs = Presentation(io.BytesIO(data))
            parts = []
            for i, slide in enumerate(prs.slides, 1):
                parts.append(f"## slide {i}")
                for shape in slide.shapes:
                    if shape.has_text_frame:
                        parts.append(shape.text_frame.text)
            return _done("\n".join(parts))
        if ext in IMAGE_EXT:
            return _ocr(data)
    except Exception as e:  # noqa: BLE001
        return "", f"error:{type(e).__name__}"
    return "", "unsupported"


def _done(text: str) -> tuple[str, str]:
    text = text.strip()
    return (text, "ok") if text else ("", "empty")


def _ocr(data: bytes) -> tuple[str, str]:
    try:
        import pytesseract
        from PIL import Image
        text = pytesseract.image_to_string(Image.open(io.BytesIO(data)))
    except Exception:  # noqa: BLE001  (Tesseract not installed or image unreadable)
        return "", "ocr_unavailable"
    return _done(text)
