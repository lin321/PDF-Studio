"""Safe redaction review, cancellation, undo, and saved output checks."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pymupdf as pdf
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QDialogButtonBox

from pdf_studio.core.document import PdfDocument
from pdf_studio.ui.main_window import MainWindow, RedactionPreviewDialog


class RedactionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source.pdf"
        with pdf.open() as raw:
            page = raw.new_page(width=500, height=400)
            page.draw_rect(page.rect, color=None, fill=(.94, .95, .97))
            page.insert_text((70, 110), "SECRET text to remove", fontsize=20)
            page.insert_text((70, 180), "Unrelated content stays", fontsize=14)
            page.insert_link({"kind": pdf.LINK_URI,
                              "from": pdf.Rect(70, 195, 220, 215),
                              "uri": "https://example.invalid/review"})
            raw.save(self.source)

    def make_window(self):
        window = MainWindow()
        window.document = PdfDocument(self.source)
        window.page_number = 0
        window._selection_page_number = 0
        return window

    def test_preview_marks_exact_area_and_defaults_to_returning(self):
        image = QPixmap(300, 200)
        image.fill(QColor("white"))
        painter = QPainter(image)
        painter.setPen(QColor("#222222"))
        painter.drawText(20, 40, "Example text")
        painter.end()
        dialog = RedactionPreviewDialog(
            None, 2, image, pdf.Rect(50, 60, 120, 100), 1.0)
        self.assertFalse(dialog.before_preview.pixmap().isNull())
        self.assertFalse(dialog.after_preview.pixmap().isNull())
        after = dialog.after_preview.pixmap().toImage()
        self.assertEqual(after.pixelColor(100, 110), QColor("black"))
        self.assertTrue(any("保存后无法恢复" in label.text()
                            for label in dialog.findChildren(type(dialog.before_preview))
                            if label.wordWrap()))
        self.assertTrue(dialog.buttons.button(
            QDialogButtonBox.StandardButton.Cancel).isDefault())
        self.assertEqual(dialog.buttons.button(
            QDialogButtonBox.StandardButton.Cancel).text(), "返回调整")
        self.assertEqual(dialog.buttons.button(
            QDialogButtonBox.StandardButton.Ok).text(), "永久移除")
        dialog.deleteLater()
        self.app.processEvents()

    def test_redaction_preserves_unselected_full_page_image_and_vector_art(self):
        path = self.root / "illustrated-page.pdf"
        with pdf.open() as raw:
            page = raw.new_page(width=500, height=400)
            background = pdf.Pixmap(pdf.csRGB, pdf.IRect(0, 0, 32, 32), 0)
            background.clear_with(245)
            page.insert_image(page.rect, stream=background.tobytes("png"))
            page.draw_polyline(
                [pdf.Point(100, 80), pdf.Point(500, 250),
                 pdf.Point(500, 400), pdf.Point(100, 400)],
                color=None, fill=(0, .65, .85), closePath=True)
            raw.save(path)

        document = PdfDocument(path)
        try:
            page = document._page(0)
            before = page.get_pixmap(alpha=False)
            selection = pdf.Rect(200, 150, 250, 180)
            self.assertNotEqual(before.pixel(50, 50), (255, 255, 255))
            self.assertNotEqual(before.pixel(400, 350), before.pixel(50, 50))

            document.redact(0, [selection])
            after = document._page(0).get_pixmap(alpha=False)
            self.assertEqual(after.pixel(50, 50), before.pixel(50, 50))
            self.assertEqual(after.pixel(400, 350), before.pixel(400, 350))
            outside_changes = [
                (x, y) for y in range(after.height) for x in range(after.width)
                if not (selection.x0 - 1 <= x <= selection.x1
                        and selection.y0 - 1 <= y <= selection.y1)
                and after.pixel(x, y) != before.pixel(x, y)
            ]
            self.assertFalse(outside_changes,
                             f"redaction changed pixels outside selection: {outside_changes[:5]}")
            self.assertEqual(after.pixel(225, 165), (0, 0, 0))
        finally:
            document.close()

    def test_redaction_keeps_full_page_background_image_visible_under_black_fill(self):
        path = self.root / "background-image-redaction.pdf"
        with pdf.open() as raw:
            page = raw.new_page(width=320, height=240)
            pixmap = pdf.Pixmap(pdf.csRGB, pdf.IRect(0, 0, 2, 2), 0)
            pixmap.set_pixel(0, 0, (220, 238, 255))
            pixmap.set_pixel(1, 0, (210, 230, 250))
            pixmap.set_pixel(0, 1, (235, 242, 255))
            pixmap.set_pixel(1, 1, (200, 225, 248))
            page.insert_image(page.rect, stream=pixmap.tobytes("png"))
            raw.save(path)

        document = PdfDocument(path)
        try:
            selection = pdf.Rect(80, 70, 220, 120)
            before = document.render_page(0, 1.0)
            preview = document.preview_redaction(0, [selection], 1.0)
            self.assertEqual(preview.samples[0:3], before.samples[0:3])
            self.assertNotEqual(preview.pixel(40, 90), (255, 255, 255))
            self.assertEqual(preview.pixel(150, 95), (0, 0, 0))

            document.redact(0, [selection])
            committed = document.render_page(0, 1.0)
            self.assertEqual(preview.samples, committed.samples)
            self.assertEqual(committed.pixel(40, 90), before.pixel(40, 90))
            self.assertEqual(committed.pixel(250, 90), before.pixel(250, 90))
            self.assertEqual(committed.pixel(150, 95), (0, 0, 0))
        finally:
            document.close()

    def test_selection_then_cancel_leaves_document_and_history_untouched(self):
        window = self.make_window()
        source_bytes = self.source.read_bytes()
        original_pixels = window.document._page(0).get_pixmap().samples
        with patch.object(window, "select_region") as select, \
             patch.object(RedactionPreviewDialog, "exec",
                          return_value=QDialog.DialogCode.Rejected), \
             patch.object(QMessageBox, "warning") as warning:
            window.redact_region()
            select.assert_called_once()
            callback, = select.call_args.args[:1]
            self.assertFalse(select.call_args.kwargs["persistent"])
            self.assertFalse(window.document.dirty)
            self.assertFalse(window.document.can_undo)
            callback(pdf.Rect(60, 80, 300, 125))
        warning.assert_not_called()
        self.assertEqual(window.document._page(0).get_pixmap().samples, original_pixels)
        self.assertIn("SECRET", window.document._page(0).get_text())
        self.assertEqual(self.source.read_bytes(), source_bytes)
        window.document.close()
        window.document = None
        window._recovery_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_confirmed_redaction_is_one_undo_and_survives_save_reopen(self):
        window = self.make_window()
        original_pixels = window.document._page(0).get_pixmap().samples
        search_rect = window.document._page(0).search_for("SECRET")[0]
        selected = search_rect + (-5, -5, 5, 5)
        with patch.object(window, "select_region") as select, \
             patch.object(RedactionPreviewDialog, "exec",
                          return_value=QDialog.DialogCode.Accepted):
            window.redact_region()
            callback, = select.call_args.args[:1]
            callback(selected)

        page = window.document._page(0)
        self.assertNotIn("SECRET", page.get_text())
        self.assertIn("Unrelated content stays", page.get_text())
        self.assertEqual(len(page.get_links()), 1)
        self.assertTrue(window.document.dirty)
        self.assertEqual(len(window.document._undo), 1)
        covered = page.get_pixmap().pixel(
            round(search_rect.x0 + search_rect.width / 2),
            round(search_rect.y0 + search_rect.height / 2))
        self.assertEqual(covered, (0, 0, 0))

        window.document.undo()
        self.assertIn("SECRET", window.document._page(0).get_text())
        self.assertEqual(window.document._page(0).get_pixmap().samples, original_pixels)
        window.document.redo()
        self.assertNotIn("SECRET", window.document._page(0).get_text())

        output = self.root / "redacted.pdf"
        window.document.save(output)
        reopened = PdfDocument(output)
        self.assertNotIn("SECRET", reopened._page(0).get_text())
        self.assertIn("Unrelated content stays", reopened._page(0).get_text())
        self.assertEqual(len(reopened._page(0).get_links()), 1)
        self.assertEqual(reopened._page(0).get_pixmap().pixel(
            round(search_rect.x0 + search_rect.width / 2),
            round(search_rect.y0 + search_rect.height / 2)), (0, 0, 0))
        reopened.close()
        window.document.undo()
        self.assertIn("SECRET", window.document._page(0).get_text())
        window.document.close()
        window.document = None
        window._recovery_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_redaction_preview_clips_selection_to_visible_page(self):
        window = self.make_window()
        with patch.object(RedactionPreviewDialog, "exec",
                          return_value=QDialog.DialogCode.Accepted), \
             patch.object(window.document, "redact") as redact:
            window._review_redaction(pdf.Rect(-20, 80, 300, 125))
        redact.assert_called_once()
        self.assertEqual(redact.call_args.args[0], 0)
        self.assertEqual(redact.call_args.args[1],
                         [window.document.page_rect(0, pdf.Rect(0, 80, 300, 125))])
        window.document.close()
        window.document = None
        window._recovery_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_redaction_targets_displayed_selection_on_cropped_rotated_pages(self):
        path = self.root / "rotated-redaction.pdf"
        rotations = (0, 90, 180, 270)
        crop = pdf.Rect(25, 30, 475, 370)
        with pdf.open() as raw:
            for rotation in rotations:
                page = raw.new_page(width=500, height=400)
                page.set_cropbox(crop)
                page.set_rotation(rotation)
            raw.save(path)

        document = PdfDocument(path)
        try:
            displayed_selection = pdf.Rect(65, 115, 180, 185)
            for number, rotation in enumerate(rotations):
                page = document._page(number)
                original_crop = pdf.Rect(page.cropbox)
                displayed_size = document.page_size(number)
                pdf_selection = document.page_rect(number, displayed_selection)
                preview = document.preview_redaction(number, [pdf_selection], scale=1.0)
                document.redact(number, [pdf_selection])
                committed = document.render_page(number, scale=1.0)

                self.assertEqual((preview.width, preview.height),
                                 (committed.width, committed.height))
                self.assertEqual(preview.samples, committed.samples)
                self.assertEqual(document.page_size(number), displayed_size)
                self.assertEqual(document.page_rotation(number), rotation)
                self.assertEqual(document._page(number).cropbox, original_crop)

                black_x = []
                black_y = []
                for y in range(committed.height):
                    for x in range(committed.width):
                        if committed.pixel(x, y) == (0, 0, 0):
                            black_x.append(x)
                            black_y.append(y)
                self.assertTrue(black_x, f"rotation {rotation} produced no black redaction")
                self.assertEqual((min(black_x), min(black_y),
                                  max(black_x) + 1, max(black_y) + 1),
                                 tuple(displayed_selection))
        finally:
            document.close()

    def test_redaction_supports_nonzero_media_box_origins(self):
        path = self.root / "nonzero-media-redaction.pdf"
        rotations = (0, 90, 180, 270)
        media = pdf.Rect(-50, -30, 450, 370)
        crop = pdf.Rect(20, 10, 420, 330)
        with pdf.open() as raw:
            for rotation in rotations:
                page = raw.new_page(width=500, height=400)
                page.set_mediabox(media)
                page.set_cropbox(crop)
                page.set_rotation(rotation)
            raw.save(path)

        document = PdfDocument(path)
        try:
            displayed_selection = pdf.Rect(65, 115, 180, 185)
            for number, rotation in enumerate(rotations):
                page = document._page(number)
                original_media = pdf.Rect(page.mediabox)
                original_crop = pdf.Rect(page.cropbox)
                original_size = document.page_size(number)
                selection = document.page_rect(number, displayed_selection)
                preview = document.preview_redaction(number, [selection], scale=1.0)
                document.redact(number, [selection])
                page = document._page(number)
                committed = document.render_page(number, scale=1.0)

                self.assertEqual(preview.samples, committed.samples)
                self.assertEqual(page.mediabox, original_media)
                self.assertEqual(page.cropbox, original_crop)
                self.assertEqual(document.page_size(number), original_size)
                self.assertEqual(document.page_rotation(number), rotation)
                black = [
                    (x, y)
                    for y in range(committed.height)
                    for x in range(committed.width)
                    if committed.pixel(x, y) == (0, 0, 0)
                ]
                self.assertTrue(black, f"rotation {rotation} produced no redaction")
                self.assertEqual(
                    (min(x for x, _ in black), min(y for _, y in black),
                     max(x for x, _ in black) + 1, max(y for _, y in black) + 1),
                    tuple(displayed_selection),
                )
        finally:
            document.close()

    def test_cropped_rotated_redaction_removes_text_and_preserves_page_layout(self):
        path = self.root / "rotated-redaction-text.pdf"
        crop = pdf.Rect(25, 30, 475, 370)
        with pdf.open() as raw:
            page = raw.new_page(width=500, height=400)
            page.insert_text((100, 150), "SECRET", fontsize=20)
            page.insert_text((280, 280), "KEEP", fontsize=18)
            page.set_cropbox(crop)
            page.set_rotation(90)
            raw.save(path)

        document = PdfDocument(path)
        try:
            page = document._page(0)
            original_size = document.page_size(0)
            original_mediabox = pdf.Rect(page.mediabox)
            original_cropbox = pdf.Rect(page.cropbox)
            keep_before = page.search_for("KEEP")[0]
            secret_display = document.display_rect(0, page.search_for("SECRET")[0])
            selected_display = secret_display + (-3, -3, 3, 3)
            selection = document.page_rect(0, selected_display)

            preview = document.preview_redaction(0, [selection], scale=1.0)
            document.redact(0, [selection])

            page = document._page(0)
            actual = document.render_page(0, scale=1.0)
            self.assertEqual(preview.samples, actual.samples)
            self.assertNotIn("SECRET", page.get_text())
            self.assertIn("KEEP", page.get_text())
            self.assertEqual(page.search_for("KEEP")[0], keep_before)
            self.assertEqual(document.page_size(0), original_size)
            self.assertEqual(page.mediabox, original_mediabox)
            self.assertEqual(page.cropbox, original_cropbox)
            self.assertEqual(page.rotation, 90)
            center_x = round(selected_display.x0 + selected_display.width / 2)
            center_y = round(selected_display.y0 + selected_display.height / 2)
            self.assertEqual(actual.pixel(center_x, center_y), (0, 0, 0))

            output = self.root / "rotated-redaction-text-output.pdf"
            document.save(output)
            reopened = PdfDocument(output)
            try:
                self.assertNotIn("SECRET", reopened._page(0).get_text())
                self.assertIn("KEEP", reopened._page(0).get_text())
                self.assertEqual(reopened.page_size(0), original_size)
                self.assertEqual(reopened.page_rotation(0), 90)
            finally:
                reopened.close()
        finally:
            document.close()


if __name__ == "__main__":
    unittest.main()
