"""Reading PDFs with PDFium: how many pages, and a page as an image.

Phones can't show a PDF inside a page, so the app shows page images instead."""

import io
import threading
from contextlib import contextmanager

import pypdfium2 as pdfium

from core.words import say

_lock = threading.Lock()  # PDFium must never be called from two threads at once

MAX_WIDTH, MAX_HEIGHT = 1400, 4200  # pixels; enough to read small print on a bill


class CannotOpen(Exception):
    """The message completes the sentence "the file wasn't added: ..."."""


@contextmanager
def _open(data: bytes):
    with _lock:
        try:
            pdf = pdfium.PdfDocument(data)
        except pdfium.PdfiumError as e:
            if e.err_code == pdfium.raw.FPDF_ERR_PASSWORD:
                raise CannotOpen(
                    say(
                        "it is locked with a password. Save a copy without the password and add that."
                    )
                ) from e
            raise CannotOpen(
                say("it can't be opened. Save it as a PDF again, or add a photo of it.")
            ) from e
        try:
            yield pdf
        finally:
            pdf.close()


def page_count(data: bytes) -> int:
    with _open(data) as pdf:
        return len(pdf)


def page_image(data: bytes, number: int) -> bytes:
    """Page `number` (from 1) as WebP."""
    with _open(data) as pdf:
        pdf.init_forms()  # so values typed into a fillable PDF are drawn too
        page = pdf[number - 1]
        width, height = page.get_size()
        out = io.BytesIO()
        image = page.render(scale=min(MAX_WIDTH / width, MAX_HEIGHT / height)).to_pil()
        image.save(out, "WEBP", quality=80)
        return out.getvalue()
