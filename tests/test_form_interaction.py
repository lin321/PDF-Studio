"""In-page form editing and persisted widget values."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pymupdf as pdf
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QLineEdit

from pdf_studio.core.document import PdfDocument
from pdf_studio.ui.main_window import MainWindow


class FormInteractionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / "form.pdf"
        with pdf.open() as raw:
            page = raw.new_page(width=500, height=700)
            page.insert_text((60, 80), "Form field test")
            text = pdf.Widget()
            text.field_name = "reviewer"
            text.field_type = pdf.PDF_WIDGET_TYPE_TEXT
            text.field_value = "Original"
            text.rect = pdf.Rect(70, 150, 280, 182)
            page.add_widget(text)
            checkbox = pdf.Widget()
            checkbox.field_name = "approved"
            checkbox.field_type = pdf.PDF_WIDGET_TYPE_CHECKBOX
            checkbox.field_value = False
            checkbox.rect = pdf.Rect(70, 220, 92, 242)
            page.add_widget(checkbox)
            choice = pdf.Widget()
            choice.field_name = "status"
            choice.field_type = pdf.PDF_WIDGET_TYPE_COMBOBOX
            choice.choice_values = ["Draft", "Approved"]
            choice.field_value = "Draft"
            choice.rect = pdf.Rect(70, 280, 260, 312)
            page.add_widget(choice)
            raw.save(self.source)
        self.window = MainWindow()
        self.window.show()
        self.window.document = PdfDocument(self.source)
        self.window._rebuild_thumbnails()
        self.window.show_page(0)
        self.window.set_canvas_mode("form")
        QTest.qWait(60)

    def tearDown(self):
        self.window._cancel_form_editor()
        self.window._recovery_timer.stop()
        self.window.document.close()
        self.window.document = None
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def _click_field(self, name):
        window = self.window
        field = next(item for item in window.document.form_fields()
                     if item["name"] == name)
        display = window.document.display_rect(0, field["rect"])
        origin = window.canvas.page_origin()
        point = QPoint(round(origin.x() + display.x0 * window.zoom + display.width * window.zoom / 2),
                       round(origin.y() + display.y0 * window.zoom + display.height * window.zoom / 2))
        QTest.mouseClick(window.canvas, Qt.MouseButton.LeftButton, pos=point)
        QTest.qWait(20)
        return field

    def test_text_field_is_edited_in_place_cancelled_and_saved(self):
        field = self._click_field("reviewer")
        overlay = self.window._active_form_editor
        self.assertIsNotNone(overlay)
        self.assertIsInstance(overlay.editor, QLineEdit)
        overlay.editor.setText("Discard draft")
        QTest.keyClick(overlay.editor, Qt.Key.Key_Escape)
        self.assertIsNone(self.window._active_form_editor)
        self.assertEqual(next(item for item in self.window.document.form_fields()
                              if item["name"] == field["name"])["value"], "Original")
        self.assertFalse(self.window.document.dirty)

        self._click_field("reviewer")
        overlay = self.window._active_form_editor
        overlay.editor.setText("Reviewed")
        QTest.keyClick(overlay.editor, Qt.Key.Key_Return)
        self.assertIsNone(self.window._active_form_editor)
        self.assertEqual(next(item for item in self.window.document.form_fields()
                              if item["name"] == "reviewer")["value"], "Reviewed")
        self.assertTrue(self.window.document.can_undo)
        self.window.document.undo()
        self.assertEqual(next(item for item in self.window.document.form_fields()
                              if item["name"] == "reviewer")["value"], "Original")
        self.window.document.redo()
        self.window.document.save()
        self.window.document.close()
        self.window.document = PdfDocument(self.source)
        self.assertEqual(next(item for item in self.window.document.form_fields()
                              if item["name"] == "reviewer")["value"], "Reviewed")

    def test_checkbox_toggles_directly_on_the_page(self):
        self._click_field("approved")
        overlay = self.window._active_form_editor
        self.assertIsNotNone(overlay)
        self.assertIsInstance(overlay.editor, QCheckBox)
        QTest.mouseClick(overlay.editor, Qt.MouseButton.LeftButton)
        value = next(item for item in self.window.document.form_fields()
                     if item["name"] == "approved")["value"]
        self.assertTrue(value not in (None, False, "", "Off", 0))
        self.assertTrue(self.window.document.can_undo)

    def test_zoom_retains_form_draft_and_tool_change_commits_once(self):
        self._click_field("reviewer")
        self.window._active_form_editor.editor.setText("Draft at new zoom")
        self.window.set_zoom(1.3)
        QTest.qWait(20)
        overlay = self.window._active_form_editor
        self.assertIsNotNone(overlay)
        self.assertEqual(overlay.editor.text(), "Draft at new zoom")
        self.assertFalse(self.window.document.dirty)
        self.window.set_canvas_mode("select")
        self.assertIsNone(self.window._active_form_editor)
        self.assertEqual(self.window.document.form_fields()[0]["value"], "Draft at new zoom")
        self.assertEqual(len(self.window.document._undo), 1)

    def test_unchanged_checkbox_dismisses_without_undo(self):
        self._click_field("approved")
        self.window.set_canvas_mode("select")
        self.assertIsNone(self.window._active_form_editor)
        self.assertFalse(self.window.document.dirty)
        self.assertFalse(self.window.document.can_undo)

    def test_failed_commit_keeps_input_and_prevents_save(self):
        self._click_field("reviewer")
        overlay = self.window._active_form_editor
        overlay.editor.setText("Retry this value")
        with (patch.object(self.window.document, "set_form_value", side_effect=PermissionError("只读")),
              patch("pdf_studio.ui.main_window.QMessageBox.warning"),
              patch.object(self.window.document, "save") as save):
            self.window.save_pdf()
            save.assert_not_called()
            self.assertIs(self.window._active_form_editor, overlay)
            self.assertEqual(overlay.editor.text(), "Retry this value")
            self.assertFalse(overlay._finished)
        self.assertTrue(self.window._commit_active_form_editor())
        self.assertEqual(self.window.document.form_fields()[0]["value"], "Retry this value")

    def test_same_name_fields_update_together_and_reopen(self):
        raw = self.window.document._document
        page = raw.new_page(width=500, height=700)
        widget = pdf.Widget()
        widget.field_name = "reviewer"
        widget.field_type = pdf.PDF_WIDGET_TYPE_TEXT
        widget.field_value = "Original"
        widget.rect = pdf.Rect(70, 150, 280, 182)
        page.add_widget(widget)
        self.window.document.set_form_value("reviewer", "Both pages")
        self.assertEqual([f["value"] for f in self.window.document.form_fields()
                          if f["name"] == "reviewer"], ["Both pages", "Both pages"])
        self.assertEqual(len(self.window.document._undo), 1)
        self.window.document.undo()
        self.assertEqual([f["value"] for f in self.window.document.form_fields()
                          if f["name"] == "reviewer"], ["Original", "Original"])
        self.window.document.redo()
        self.window.document.save()
        reopened = PdfDocument(self.source)
        try:
            self.assertEqual([f["value"] for f in reopened.form_fields()
                              if f["name"] == "reviewer"], ["Both pages", "Both pages"])
        finally:
            reopened.close()

    def test_radio_group_selects_one_option_and_preserves_group_after_reopen(self):
        raw = self.window.document._document
        page = raw[0]
        refs = []
        for index in range(2):
            widget = pdf.Widget()
            widget.field_name = "decision"
            widget.field_type = pdf.PDF_WIDGET_TYPE_CHECKBOX
            widget.rect = pdf.Rect(320, 150 + index * 40, 342, 172 + index * 40)
            refs.append(page.add_widget(widget).xref)
        parent = raw.get_new_xref()
        kids = " ".join(f"{xref} 0 R" for xref in refs)
        raw.update_object(parent, f"<< /FT /Btn /Ff 32768 /T (decision) /Kids [{kids}] /V /Off >>")
        for xref, state in zip(refs, ["Accept", "Decline"]):
            _, on = raw.xref_get_key(xref, "AP/N/Yes")
            _, off = raw.xref_get_key(xref, "AP/N/Off")
            raw.xref_set_key(xref, "AP/N", f"<< /{state} {on} /Off {off} >>")
            raw.xref_set_key(xref, "Parent", f"{parent} 0 R")
            for key in ("T", "FT", "Ff", "V"):
                raw.xref_set_key(xref, key, "null")
        _, fields = raw.xref_get_key(raw.pdf_catalog(), "AcroForm/Fields")
        refs_to_keep = [f["xref"] for f in self.window.document.form_fields()
                        if f["name"] != "decision"]
        raw.xref_set_key(raw.pdf_catalog(), "AcroForm/Fields",
                        "[" + " ".join(f"{x} 0 R" for x in [*refs_to_keep, parent]) + "]")
        # Reload clears MuPDF's cached button states after fixture construction.
        raw.saveIncr()
        self.window.document.close()
        self.window.document = PdfDocument(self.source)
        doc = self.window.document
        fields = [f for f in doc.form_fields() if f["name"] == "decision"]
        doc.set_form_value("decision", True, field_xref=fields[1]["xref"])
        self.assertEqual([f["value"] for f in doc.form_fields() if f["name"] == "decision"],
                         ["Off", "Decline"])
        doc.set_form_value("decision", True, field_xref=fields[0]["xref"])
        self.assertEqual([f["value"] for f in doc.form_fields() if f["name"] == "decision"],
                         ["Accept", "Off"])
        doc.undo()
        self.assertEqual([f["value"] for f in doc.form_fields() if f["name"] == "decision"],
                         ["Off", "Decline"])
        doc.redo()
        doc.save()
        reopened = PdfDocument(self.source)
        try:
            self.assertEqual([f["value"] for f in reopened.form_fields() if f["name"] == "decision"],
                             ["Accept", "Off"])
        finally:
            reopened.close()

    def test_dropdown_choice_commits_from_the_inline_editor(self):
        self._click_field("status")
        overlay = self.window._active_form_editor
        self.assertIsNotNone(overlay)
        self.assertIsInstance(overlay.editor, QComboBox)
        combo = overlay.editor
        combo.showPopup()
        popup = combo.view()
        target = popup.visualRect(combo.model().index(1, 0)).center()
        QTest.mouseClick(popup.viewport(), Qt.MouseButton.LeftButton, pos=target)
        value = next(item for item in self.window.document.form_fields()
                     if item["name"] == "status")["value"]
        self.assertEqual(value, "Approved")


if __name__ == "__main__":
    unittest.main()
