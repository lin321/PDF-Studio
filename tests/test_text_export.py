"""Text export permissions, source protection and atomic failure handling."""
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import unittest
from unittest.mock import patch

import pymupdf as pdf

from pdf_studio.core.document import PdfDocument
from pdf_studio.core.text_export import export_text


class TextExportTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / "source.pdf"
        with pdf.open() as raw:
            raw.new_page().insert_text((72, 72), "First page")
            raw.new_page().insert_text((72, 72), "Second page")
            raw.save(self.source)
        self.document = PdfDocument(self.source)

    def tearDown(self):
        self.document.close()
        self.temp.cleanup()

    def test_success_uses_current_document_and_preserves_source_state(self):
        self.document.set_metadata(title="Unsaved title")
        self.document._document[0].insert_text((72, 120), "Current in-memory text")
        source_bytes = self.source.read_bytes()
        before = (self.document.path, self.document._revision,
                  self.document._saved_revision, len(self.document._undo),
                  len(self.document._redo), self.document.dirty)
        expected = "\n\n".join(page.get_text() for page in self.document._document)
        output = self.root / "exported.txt"
        output.write_text("Old output", encoding="utf-8")

        self.assertEqual(export_text(self.document, output), output)

        self.assertEqual(output.read_text(encoding="utf-8"), expected)
        self.assertIn("Current in-memory text", expected)
        self.assertEqual(self.source.read_bytes(), source_bytes)
        self.assertEqual((self.document.path, self.document._revision,
                          self.document._saved_revision, len(self.document._undo),
                          len(self.document._redo), self.document.dirty), before)
        self.assertEqual(list(self.root.glob(".pdf-studio-text-*.tmp")), [])

    def test_no_copy_permission_rejects_without_touching_destination(self):
        restricted_path = self.root / "restricted.pdf"
        with pdf.open(self.source) as raw:
            raw.save(restricted_path, encryption=pdf.PDF_ENCRYPT_AES_256,
                     user_pw="reader", owner_pw="owner", permissions=pdf.PDF_PERM_PRINT)
        restricted = PdfDocument(restricted_path)
        self.addCleanup(restricted.close)
        self.assertTrue(restricted.authenticate("reader"))
        self.assertFalse(restricted._document.permissions & pdf.PDF_PERM_COPY)
        output = self.root / "restricted.txt"
        output.write_bytes(b"Keep original output")

        with self.assertRaisesRegex(PermissionError, "不允许提取文字"):
            export_text(restricted, output)

        self.assertEqual(output.read_bytes(), b"Keep original output")
        self.assertEqual(list(self.root.glob(".pdf-studio-text-*.tmp")), [])

    def test_source_pdf_and_link_aliases_cannot_be_output(self):
        original = self.source.read_bytes()
        symlink = self.root / "symlink.txt"
        symlink.symlink_to(self.source)
        hardlink = self.root / "hardlink.txt"
        os.link(self.source, hardlink)
        for destination in (self.source, symlink, hardlink):
            with self.subTest(destination=destination.name):
                with self.assertRaisesRegex(ValueError, "不能覆盖当前 PDF"):
                    export_text(self.document, destination)
                self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual(list(self.root.glob(".pdf-studio-text-*.tmp")), [])

    def test_write_failure_keeps_existing_destination_and_cleans_staging(self):
        output = self.root / "existing.txt"
        output.write_bytes(b"Complete old output")
        original_fdopen = os.fdopen

        class FailingWriter:
            def __init__(self, *args, **kwargs):
                self.handle = original_fdopen(*args, **kwargs)

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                self.handle.close()

            def write(self, text):
                self.handle.write(text[:4])
                self.handle.flush()
                raise OSError("simulated partial write")

        with patch("pdf_studio.core.text_export.os.fdopen", side_effect=FailingWriter):
            with self.assertRaisesRegex(OSError, "partial write"):
                export_text(self.document, output)

        self.assertEqual(output.read_bytes(), b"Complete old output")
        self.assertEqual(list(self.root.glob(".pdf-studio-text-*.tmp")), [])
        self.assertFalse(self.document.dirty)

    def test_replace_failure_keeps_existing_destination_and_cleans_staging(self):
        output = self.root / "existing.txt"
        output.write_bytes(b"Complete old output")
        with patch("pdf_studio.core.text_export.os.replace",
                   side_effect=OSError("simulated replace failure")):
            with self.assertRaisesRegex(OSError, "replace failure"):
                export_text(self.document, output)

        self.assertEqual(output.read_bytes(), b"Complete old output")
        self.assertEqual(list(self.root.glob(".pdf-studio-text-*.tmp")), [])
        self.assertFalse(self.document.dirty)


if __name__ == "__main__":
    unittest.main()
