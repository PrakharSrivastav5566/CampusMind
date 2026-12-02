"""Shared PDF text extraction (PyMuPDF), OCR fallback (Tesseract), and chunking."""

from dataclasses import dataclass
import io
from pathlib import Path
import re
from PIL import Image
import pymupdf
import pytesseract

from app.core.logging import get_logger

logger = get_logger(__name__)

MIN_CHARS_FOR_NATIVE_PAGE = 40


class InvalidPDFError(ValueError):
    """Raised when an uploaded PDF is malformed, encrypted, empty, or contains no readable text."""


@dataclass(frozen=True)
class ExtractedPage:
    """Text extracted from a single PDF page."""

    page_number: int
    text: str
    ocr_used: bool


@dataclass(frozen=True)
class ExtractedDocument:
    """Combined PDF extraction result across all pages."""

    page_count: int
    ocr_used: bool
    full_text: str
    pages: list[ExtractedPage]


@dataclass(frozen=True)
class TextChunk:
    """Chunked segment ready for embedding and pgvector storage."""

    chunk_index: int
    page_number: int
    section_title: str | None
    content: str


def extract_pdf_text(pdf_path: Path) -> ExtractedDocument:
    """Extract text from a PDF using PyMuPDF, falling back to Tesseract OCR for scanned pages."""
    pages: list[ExtractedPage] = []
    any_ocr = False

    try:
        with pymupdf.open(str(pdf_path)) as doc:
            if getattr(doc, "needs_pass", False):
                raise InvalidPDFError("Password-protected or encrypted PDFs are not supported.")
            page_count = len(doc)
            if page_count == 0:
                raise InvalidPDFError("Uploaded PDF contains no pages.")
            for idx, page in enumerate(doc, start=1):
                native_text = (page.get_text("text") or "").strip()
                used_ocr = False

                if len(native_text) < MIN_CHARS_FOR_NATIVE_PAGE:
                    try:
                        pixmap = page.get_pixmap(dpi=200)
                        img_bytes = pixmap.tobytes("png")
                        with Image.open(io.BytesIO(img_bytes)) as img:
                            ocr_text = (pytesseract.image_to_string(img) or "").strip()
                        if len(ocr_text) > len(native_text):
                            native_text = ocr_text
                            used_ocr = True
                            any_ocr = True
                    except Exception as exc:
                        logger.warning("OCR fallback failed on page %d: %s", idx, exc)

                cleaned = re.sub(r"\n{3,}", "\n\n", native_text).strip()
                pages.append(ExtractedPage(page_number=idx, text=cleaned, ocr_used=used_ocr))
    except InvalidPDFError:
        raise
    except Exception as exc:
        raise InvalidPDFError(f"Could not read or parse PDF file: {exc}") from exc

    full_text = "\n\n".join(
        f"[Page {p.page_number}]\n{p.text}" for p in pages if p.text
    ).strip()

    if not full_text:
        raise InvalidPDFError(
            "No readable text could be extracted from this PDF (including OCR fallback)."
        )

    return ExtractedDocument(
        page_count=page_count,
        ocr_used=any_ocr,
        full_text=full_text,
        pages=pages,
    )


def _detect_section_heading(paragraph: str) -> str | None:
    first_line = paragraph.splitlines()[0].strip() if paragraph else ""
    if 3 <= len(first_line) <= 80 and not first_line.endswith("."):
        if first_line.isupper() or re.match(r"^(\d+\.?\s+)?[A-Z][A-Za-z0-9\s,&/-]{2,60}$", first_line):
            return first_line
    return None


def chunk_extracted_document(
    extracted: ExtractedDocument,
    chunk_size: int = 850,
    overlap: int = 120,
) -> list[TextChunk]:
    """Split extracted pages into overlapping, page-aware text chunks."""
    chunks: list[TextChunk] = []
    chunk_idx = 0

    for page in extracted.pages:
        if not page.text:
            continue
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", page.text) if p.strip()]
        current_buf = ""
        current_section: str | None = None

        for para in paragraphs:
            heading = _detect_section_heading(para)
            if heading:
                current_section = heading

            candidate = f"{current_buf}\n\n{para}".strip() if current_buf else para
            if len(candidate) <= chunk_size:
                current_buf = candidate
                continue

            if current_buf:
                chunks.append(
                    TextChunk(
                        chunk_index=chunk_idx,
                        page_number=page.page_number,
                        section_title=current_section,
                        content=current_buf,
                    )
                )
                chunk_idx += 1
                tail = current_buf[-overlap:] if overlap > 0 else ""
                current_buf = f"{tail}\n{para}".strip()
            else:
                # Split oversized single paragraph deterministically
                start = 0
                while start < len(para):
                    end = min(start + chunk_size, len(para))
                    piece = para[start:end].strip()
                    if piece:
                        chunks.append(
                            TextChunk(
                                chunk_index=chunk_idx,
                                page_number=page.page_number,
                                section_title=current_section,
                                content=piece,
                            )
                        )
                        chunk_idx += 1
                    if end >= len(para):
                        break
                    start = max(0, end - overlap)
                current_buf = ""

        if current_buf:
            chunks.append(
                TextChunk(
                    chunk_index=chunk_idx,
                    page_number=page.page_number,
                    section_title=current_section,
                    content=current_buf,
                )
            )
            chunk_idx += 1

    return chunks
