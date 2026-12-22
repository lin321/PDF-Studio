"""Annotation filtering, batch selection, undo and reopen coverage."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf as pdf
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from pdf_studio.core.document import PdfDocument
from pdf_studio.ui.annotations_dialog import AnnotationsDialog


class AnnotationsDialogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / "annotations.pdf"
        with pdf.open() as raw:
            first = raw.new_page(width=420, height=600)
            first.insert_text((50, 90), "alpha note")
            first.insert_text((50, 140), "beta highlight")
            raw.new_page(width=420, height=600).insert_text((50, 90), "gamma note")
            raw.save(self.source)

    def tearDown(self):
        self.temp.cleanup()

    def test_filter_by_page_type_and_content_then_select_visible(self):
        entries = [
            {"page": 0, "kind": "Text", "type_label": "便签",
             "content": "alpha note", "label": "第 1 页 · 便签 · alpha note"},
            {"page": 0, "kind": "Highlight", "type_label": "高亮",
             "content": "beta highlight", "label": "第 1 页 · 高亮 · beta highlight"},
            {"page": 1, "kind": "Text", "type_label": "便签",
             "content": "gamma note", "label": "第 2 页 · 便签 · gamma note"},
        ]
        dialog = AnnotationsDialog(entries)
        dialog.page_filter.setCurrentIndex(dialog.page_filter.findData(0))
        dialog.type_filter.setCurrentIndex(dialog.type_filter.findData("Highlight"))
        dialog.text_filter.setText("beta")
        self.assertEqual(dialog.listing.count(), 1)
        self.assertEqual(dialog.filtered_entries()[0]["content"], "beta highlight")
        dialog.select_visible.click()
        self.assertEqual(len(dialog.selected_entries()), 1)
        dialog.deleteLater()
        self.app.processEvents()

    def test_long_author_filter_and_annotation_label_remain_readable(self):
        author = "审阅人员及文档协作者" * 8
        label = "第 2 页 · 高亮 · 含有较长描述的批注内容"
        dialog = AnnotationsDialog([{
            "page": 1, "kind": "Highlight", "type_label": "高亮",
            "author": author, "content": "内容", "label": label,
        }])
        required_width = dialog.author_filter.fontMetrics().horizontalAdvance(author) + 36
        self.assertEqual(
            dialog.author_filter.view().minimumWidth(),
            min(520, max(240, required_width)),
        )
        dialog.show()
        self.app.processEvents()
        dialog.author_filter.showPopup()
        self.app.processEvents()
        self.assertLessEqual(dialog.author_filter.view().width(), 520)
        dialog.author_filter.hidePopup()
        self.assertEqual(dialog.author_filter.itemData(
            dialog.author_filter.findData(author), Qt.ItemDataRole.ToolTipRole), author)
        self.assertEqual(dialog.listing.item(0).toolTip(), label)
        dialog.deleteLater()
        self.app.processEvents()

    def test_filtered_batch_delete_undo_redo_and_saved_reopen(self):
        document = PdfDocument(self.source)
        first_text = document.search("alpha note")[0][1][0]
        second_text = document.search("beta highlight")[0][1][0]
        document.annotate(0, "note", rect=first_text, text="alpha comment")
        document.annotate(0, "highlight", rect=second_text)
        entries = document.annotation_list()
        self.assertEqual(len(entries), 2)

        dialog = AnnotationsDialog(entries)
        dialog.type_filter.setCurrentIndex(dialog.type_filter.findData("Highlight"))
        dialog.select_visible.click()
        selected = dialog.selected_entries()
        self.assertEqual([entry["kind"] for entry in selected], ["Highlight"])
        document.remove_annotations(selected)
        self.assertEqual(len(document.annotation_list()), 1)
        document.undo()
        self.assertEqual(len(document.annotation_list()), 2)
        document.redo()
        self.assertEqual(len(document.annotation_list()), 1)
        document.save()
        document.close()

        reopened = PdfDocument(self.source)
        reopened_entries = reopened.annotation_list()
        self.assertEqual(len(reopened_entries), 1)
        self.assertEqual(reopened_entries[0]["kind"], "Text")
        reopened.close()
        dialog.deleteLater()
        self.app.processEvents()

    def test_author_filter_distinguishes_unsigned_and_persists_across_refresh(self):
        document = PdfDocument(self.source)
        self.addCleanup(document.close)
        for page, author in [(0, "校对"), (0, ""), (1, "校对"), (1, "编辑")]:
            document.annotate(page, "note", rect=pdf.Rect(60, 130, 90, 160),
                              text="核对标题", style={"author": author})
        dialog = AnnotationsDialog(document.annotation_list())
        self.addCleanup(dialog.deleteLater)
        dialog.author_filter.setCurrentText("未署名")
        dialog.select_visible.click()
        self.assertEqual(dialog.current_entry()["author"], "")
        dialog.author_filter.setCurrentText("校对")
        self.assertFalse(dialog.remove.isEnabled())
        dialog.type_filter.setCurrentText("便签")
        dialog.text_filter.setText("标题")
        dialog.page_filter.setCurrentText("第 2 页")
        self.assertEqual([entry["author"] for entry in dialog.filtered_entries()], ["校对"])
        dialog.page_filter.setCurrentIndex(0)
        dialog.set_entries(document.annotation_list())
        dialog.select_visible.click()
        self.assertEqual(len(dialog.selected_entries()), 2)
        document.remove_annotations(dialog.selected_entries())
        dialog.set_entries(document.annotation_list())
        self.assertEqual(dialog.author_filter.currentText(), "全部作者")
        self.assertFalse(dialog.remove.isEnabled())
        document.undo()
        self.assertEqual(len(document.annotation_list()), 4)
        document.redo()
        document.save()
        reopened = PdfDocument(self.source)
        self.addCleanup(reopened.close)
        self.assertEqual([entry["author"] for entry in reopened.annotation_list()], ["", "编辑"])

    def test_replace_suggestions_are_not_selected_as_ordinary_strikeouts(self):
        document = PdfDocument(self.source)
        self.addCleanup(document.close)
        bounds = document.search("alpha note")[0][1][0]
        document.annotate(0, "strikeout", rect=bounds)
        document.annotate(0, "replace", rect=bounds, text="new wording")
        dialog = AnnotationsDialog(document.annotation_list())
        self.addCleanup(dialog.deleteLater)
        for label, content in [("替换符", "new wording"), ("删除线", "")]:
            dialog.type_filter.setCurrentText(label)
            dialog.select_visible.click()
            self.assertEqual([entry["content"] for entry in dialog.selected_entries()], [content])


if __name__ == "__main__":
    unittest.main()
