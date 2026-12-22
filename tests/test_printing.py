"""Verify the pages and placement emitted by the Qt PDF print engine."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pymupdf as pdf
from PySide6.QtCore import QMarginsF
from PySide6.QtGui import QPageLayout, QPageRanges, QPageSize
from PySide6.QtPrintSupport import QPrinter
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox

from pdf_studio.core.document import PdfDocument
from pdf_studio.ui.main_window import MainWindow
from pdf_studio.ui.printing import (
    PrintSettingsDialog, parse_print_ranges, print_document, print_pages,
)


class PrintingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.source = Path(folder.name) / "source.pdf"
        self.output = Path(folder.name) / "print.pdf"
        with pdf.open() as raw:
            for index, color in enumerate(((1, 0, 0), (0, 1, 0), (0, 0, 1), (0, 0, 0))):
                page = raw.new_page(width=180, height=360)
                page.draw_rect(page.rect, color=None, fill=color)
                if index == 1:
                    page.set_rotation(90)
            raw.save(self.source)
        self.window = MainWindow()
        self.window.document = PdfDocument(self.source)
        self.window.page_number = 1
        self.printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        self.printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
        self.printer.setOutputFileName(str(self.output))
        self.printer.setResolution(144)
        self.printer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
        self.printer.setPageMargins(QMarginsF(20, 40, 60, 80), QPageLayout.Unit.Point)

    def tearDown(self):
        self.window.document.close()
        self.window.document = None
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def _print_colors(self, mode, ranges="", selection=()):
        self.printer.setPrintRange(mode)
        self.printer.setPageRanges(QPageRanges.fromString(ranges))
        pages = print_pages(self.printer, 4, 1, selection)
        self.assertTrue(print_document(self.printer, self.window.document, pages,
                                       self.window._run_progress_steps))
        with pdf.open(self.output) as result:
            colors = []
            for page in result:
                image = page.get_pixmap()
                colors.append(tuple(round(value / 255) for value in image.pixel(
                    image.width // 2, image.height // 2)))
            return colors

    def test_chinese_print_settings_parse_ranges_and_configure_pdf_output(self):
        self.assertEqual(parse_print_ranges("1, 3-4,3", 4), [0, 2, 3])
        for invalid in ("", "0", "4-2", "1,5", "one"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_print_ranges(invalid, 4)

        dialog = PrintSettingsDialog(self.printer, 4, 1, [0, 2], self.window)
        self.assertEqual(dialog.windowTitle(), "打印")
        paper_labels = [dialog.paper_size.itemText(index)
                        for index in range(dialog.paper_size.count())]
        self.assertTrue(any("美式信纸" in label for label in paper_labels))
        self.assertTrue(any("美式法律纸" in label for label in paper_labels))
        dialog.destination.setCurrentIndex(dialog.destination.findData("__pdf__"))
        dialog.range_mode.setCurrentIndex(dialog.range_mode.findData("range"))
        dialog.page_range.setText("1,3-4")
        dialog.order.setCurrentIndex(dialog.order.findData(QPrinter.PageOrder.LastPageFirst))
        self.assertTrue(dialog.print_button.isEnabled())
        dialog._accept_valid()
        self.assertEqual(dialog.selected_pages(), [0, 2, 3])
        dialog.configure_printer()
        self.assertEqual(
            print_pages(self.printer, 4, 1, [0, 2]), [3, 2, 0])
        dialog.deleteLater()
        self.app.processEvents()

    def test_output_matches_all_disjoint_reverse_and_selected_pages(self):
        colors = [(1, 0, 0), (0, 1, 0), (0, 0, 1), (0, 0, 0)]
        self.assertEqual(self._print_colors(QPrinter.PrintRange.AllPages), colors)
        self.assertEqual(self._print_colors(QPrinter.PrintRange.PageRange, "1,3-4"),
                         [colors[0], colors[2], colors[3]])
        self.printer.setPageOrder(QPrinter.PageOrder.LastPageFirst)
        self.assertEqual(self._print_colors(QPrinter.PrintRange.Selection, selection=[0, 2]),
                         [colors[2], colors[0]])
        self.assertFalse(self.window.document.dirty)
        self.assertFalse(self.window.document.can_undo)

    def test_print_command_centers_only_current_rotated_page_with_asymmetric_margins(self):
        def accept(dialog):
            dialog.destination.setCurrentIndex(dialog.destination.findData("__pdf__"))
            dialog.range_mode.setCurrentIndex(dialog.range_mode.findData("current"))
            dialog.printer.setPageLayout(self.printer.pageLayout())
            return QDialog.DialogCode.Accepted

        with patch.object(PrintSettingsDialog, "exec", accept), \
             patch.object(QFileDialog, "getSaveFileName", return_value=(str(self.output), "PDF 文件 (*.pdf)")), \
             patch.object(QMessageBox, "warning") as warning:
            self.window.print_pdf()
            warning.assert_not_called()
        with pdf.open(self.output) as result:
            self.assertEqual(len(result), 1)
            page = result[0]
            bounds = page.get_image_info()[0]["bbox"]
            self.assertAlmostEqual(bounds[0], 20, delta=1)
            self.assertAlmostEqual(page.rect.width - bounds[2], 60, delta=1)
            self.assertAlmostEqual((bounds[1] + bounds[3]) / 2, page.rect.height / 2 - 20, delta=1)
            self.assertAlmostEqual((bounds[2] - bounds[0]) / (bounds[3] - bounds[1]), 2, delta=.01)
            self.assertGreater(page.get_pixmap().pixel(300, 400)[1], 240)

    def test_cancel_or_failure_protects_existing_output_and_source(self):
        def cancel_after_one(title, text, count, draw):
            draw(0)
            return False

        self.output.write_bytes(b"original")
        document = self.window.document
        self.assertFalse(print_document(self.printer, document, [0, 1], cancel_after_one))
        with patch.object(document, "render_page", side_effect=RuntimeError("render")):
            with self.assertRaisesRegex(RuntimeError, "render"):
                print_document(self.printer, document, [0], self.window._run_progress_steps)
        self.assertEqual(self.output.read_bytes(), b"original")
        self.assertEqual(set(self.source.parent.iterdir()), {self.source, self.output})
        self.printer.setOutputFileName(str(self.source))
        with self.assertRaises(ValueError):
            print_document(self.printer, document, [0], cancel_after_one)

    def test_invalid_or_canceled_range_never_starts_a_job(self):
        self.printer.setPrintRange(QPrinter.PrintRange.PageRange)
        self.printer.setFromTo(3, 5)
        with self.assertRaises(ValueError):
            print_pages(self.printer, 4, 1, [])
        self.printer.setPrintRange(QPrinter.PrintRange.Selection)
        with self.assertRaises(ValueError):
            print_pages(self.printer, 4, 1, [])
        with patch.object(PrintSettingsDialog, "exec", return_value=QDialog.DialogCode.Rejected), \
             patch.object(self.window.document, "render_page") as render:
            self.window.print_pdf()
            render.assert_not_called()
        with patch.object(self.window, "_resolve_pending_inline_edits", return_value=False), \
             patch.object(PrintSettingsDialog, "exec") as execute:
            self.window.print_pdf()
            execute.assert_not_called()
