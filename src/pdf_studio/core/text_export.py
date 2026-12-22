"""Permission-aware, atomic export of the current PDF's text."""

from pathlib import Path
import os
import tempfile

import pymupdf as pdf


def export_text(document, output):
    """Write the current document text as UTF-8 without changing its state."""
    if not document._document.permissions & pdf.PDF_PERM_COPY:
        raise PermissionError("此 PDF 不允许提取文字")
    destination = Path(output).expanduser().resolve()
    if document.path and (destination == document.path or (
            destination.exists() and destination.samefile(document.path))):
        raise ValueError("文字导出文件不能覆盖当前 PDF")
    text = "\n\n".join(page.get_text() for page in document._document)
    descriptor, temporary = tempfile.mkstemp(
        prefix=".pdf-studio-text-", suffix=".tmp", dir=destination.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, destination)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return destination
