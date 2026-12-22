"""Header, footer and page-number groups: preview, persistence and undo."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pymupdf as pdf
from PySide6.QtCore import QEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QFormLayout, QLabel

from pdf_studio.core.document import PdfDocument
from pdf_studio.ui.localization import install_chinese_ui
from pdf_studio.ui.main_window import MainWindow
from pdf_studio.ui.page_furniture import PageFurnitureDialog


def spec(**changes):
    value = {
        "label": "合同页眉与页码",
        "header": "小乙项目 · 内部资料",
        "header_align": 0,
        "footer": "请妥善保管",
        "footer_align": 0,
        "page_format": "第 {page} 页 / 共 {pages} 页",
        "start_number": 1,
        "page_align": 2,
        "page_number_position": "页脚",
        "all_pages": False,
        "pages": [0, 1, 2, 3],
        "page_filter": "全部页面",
        "family": "系统字体",
        "fontsize": 10,
        "color": [.15, .2, .28],
        "bold": False,
        "italic": False,
        "margin_x": 30,
        "margin_top": 24,
        "margin_bottom": 24,
    }
    value.update(changes)
    return value


class PageFurnitureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        install_chinese_ui(cls.app)

    def setUp(self):
        self.enterContext(patch(
            "pdf_studio.ui.main_window.QMessageBox.warning",
            side_effect=lambda _parent, title, message: self.fail(
                f"Unexpected warning dialog: {title}: {message}"),
        ))
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.path = self.root / "source.pdf"
        with pdf.open() as raw:
            for number in range(4):
                page = raw.new_page(width=500, height=700)
                page.insert_text((60, 90), f"BASE PAGE {number + 1}", fontsize=18)
            raw[1].set_rotation(90)
            raw.save(self.path)
        self.document = PdfDocument(self.path)

    def tearDown(self):
        self.document.close()
        self.temp.cleanup()

    def test_apply_page_furniture_creates_searchable_group_and_keeps_page_count(self):
        self.document._document[0].add_text_annot((80, 130), "Keep ordinary note")
        self.document._document[0].insert_link({
            "kind": pdf.LINK_URI,
            "from": pdf.Rect(60, 160, 210, 185),
            "uri": "https://example.invalid/furniture",
        })
        identifier = self.document.apply_page_furniture(spec(pages=[0, 2]))
        self.assertEqual(self.document.page_count, 4)
        self.assertEqual(len(self.document._undo), 1)
        group, = self.document.page_furniture_list()
        self.assertEqual(group["id"], identifier)
        self.assertEqual(group["pages"], [0, 2])
        self.assertEqual(group["label"], "合同页眉与页码")
        self.assertEqual(self.document._document[0].first_annot.info["content"],
                         "Keep ordinary note")
        self.assertEqual(self.document._document[0].get_links()[0]["uri"],
                         "https://example.invalid/furniture")
        for number in (0, 2):
            texts = [item["text"] for item in self.document.editable_page_texts(number)
                     if item.get("group_id") == identifier]
            self.assertEqual(len(texts), 3)
            page_text = self.document._document[number].get_text()
            self.assertIn("小乙项目", page_text)
            self.assertIn("请妥善保管", page_text)
        self.assertNotIn("小乙项目", self.document._document[1].get_text())
        self.assertIn("第 1 页 / 共 4 页", self.document._document[0].get_text())
        self.assertIn("第 3 页 / 共 4 页", self.document._document[2].get_text())

        output = self.root / "furniture.pdf"
        self.document.save(output)
        reopened = PdfDocument(output)
        try:
            saved, = reopened.page_furniture_list()
            self.assertEqual(saved["id"], identifier)
            self.assertEqual(saved["pages"], [0, 2])
            self.assertIn("第 1 页 / 共 4 页", reopened._document[0].get_text())
            self.assertIn("小乙项目", reopened._document[2].get_text())
            self.assertEqual(reopened._document[0].get_links()[0]["uri"],
                             "https://example.invalid/furniture")
            self.assertEqual(reopened._document[0].first_annot.info["content"],
                             "Keep ordinary note")
            reopened.apply_page_furniture(
                spec(label="保存后更新", header="新版本", footer="",
                     page_format="第{page}页", pages=[1, 3]),
                group_id=identifier,
            )
            self.assertEqual(reopened.page_furniture_list()[0]["pages"], [1, 3])
            reopened.remove_page_furniture(identifier)
            self.assertEqual(reopened.page_furniture_list(), [])
            cleaned = self.root / "cleaned-furniture.pdf"
            reopened.save(cleaned)
            with pdf.open(cleaned) as clean_doc:
                self.assertNotIn("新版本", clean_doc[1].get_text())
                self.assertEqual(clean_doc[0].get_links()[0]["uri"],
                                 "https://example.invalid/furniture")
                self.assertEqual(clean_doc[0].first_annot.info["content"],
                                 "Keep ordinary note")
        finally:
            reopened.close()

    def test_odd_even_page_numbering_respects_start_and_rotated_page(self):
        identifier = self.document.apply_page_furniture(spec(
            header="", footer="", page_format="{page}/{pages}",
            start_number=8, page_align=1, pages=[0, 1, 2, 3],
            page_filter="仅偶数页",
        ))
        group, = self.document.page_furniture_list()
        self.assertEqual(group["pages"], [1, 3])
        self.assertNotIn("8/2", self.document._document[0].get_text())
        self.assertIn("8/4", self.document._document[1].get_text())
        self.assertIn("10/4", self.document._document[3].get_text())
        self.assertEqual(self.document.page_rotation(1), 90)
        self.assertIn("{page}", group["spec"]["page_format"])
        self.assertTrue(self.document.editable_page_texts(1))
        self.assertEqual(group["id"], identifier)

    def test_wps_number_styles_and_header_position_render_correctly(self):
        styles = [
            ("{page}", "1"),
            ("第{page}/{pages}页", "第1/4页"),
            ("{page}/{pages}", "1/4"),
            ("第{page}页", "第1页"),
            ("第{page}页，共{pages}页", "第1页，共4页"),
        ]
        for template, expected in styles:
            with self.subTest(template=template):
                document = PdfDocument(self.path)
                try:
                    document.apply_page_furniture(spec(
                        header="", footer="", page_format=template,
                        pages=[0, 1, 2, 3], page_number_position="页眉",
                    ))
                    self.assertIn(expected, document._document[0].get_text())
                    self.assertEqual(document.page_furniture_list()[0]["spec"][
                        "page_number_position"], "页眉")
                    self.assertGreater(document._document[0].get_pixmap().width, 0)
                finally:
                    document.close()

    def test_page_range_modes_match_wps_scope_choices(self):
        from_current = spec(header="", footer="", page_format="{page}/{pages}",
                            scope_mode="从当前页开始", scope_start_page=2,
                            pages=[2, 3])
        identifier = self.document.apply_page_furniture(from_current)
        self.assertEqual(self.document.page_furniture_list()[0]["pages"], [2, 3])
        self.assertIn("2/4", self.document._document[3].get_text())
        self.document.remove_page_furniture(identifier)

        current_only = spec(header="", footer="", page_format="{page}",
                            scope_mode="仅当前页添加", scope_start_page=1,
                            pages=[1])
        identifier = self.document.apply_page_furniture(current_only)
        self.assertEqual(self.document.page_furniture_list()[0]["pages"], [1])
        self.assertNotIn("第 1 页", self.document._document[0].get_text())
        self.assertEqual(self.document.page_furniture_list()[0]["spec"]["scope_mode"],
                         "仅当前页添加")

    def test_update_replaces_existing_group_and_delete_undo_redo(self):
        identifier = self.document.apply_page_furniture(spec(pages=[0, 1]))
        self.document.apply_page_furniture(
            spec(label="更新后的页码", header="新版页眉", footer="",
                 page_format="{page}-{pages}", pages=[1, 2, 3]),
            group_id=identifier,
        )
        self.assertEqual(len(self.document._undo), 2)
        group, = self.document.page_furniture_list()
        self.assertEqual(group["label"], "更新后的页码")
        self.assertEqual(group["pages"], [1, 2, 3])
        self.assertEqual(sum(item.get("group_id") == identifier
                             for item in self.document.editable_page_texts(1)), 2)
        self.assertNotIn("合同页眉", self.document._document[0].get_text())
        self.document.undo()
        self.assertEqual(self.document.page_furniture_list()[0]["pages"], [0, 1])
        self.document.redo()
        self.assertEqual(self.document.page_furniture_list()[0]["pages"], [1, 2, 3])
        self.document.remove_page_furniture(identifier)
        self.assertEqual(self.document.page_furniture_list(), [])
        self.document.undo()
        self.assertEqual(self.document.page_furniture_list()[0]["id"], identifier)
        self.document.redo()
        self.assertEqual(self.document.page_furniture_list(), [])

    def test_canceling_bulk_page_furniture_apply_rolls_back(self):
        progress = []

        def cancel_during_apply(value, total):
            progress.append((value, total))
            return value < 6

        with self.assertRaises(InterruptedError):
            self.document.apply_page_furniture(
                spec(pages=[0, 1, 2, 3]),
                progress_callback=cancel_during_apply,
            )

        self.assertEqual(progress[-1], (6, 8))
        self.assertEqual(len(progress), 6)
        self.assertEqual(self.document.page_furniture_list(), [])
        self.assertFalse(self.document.dirty)
        self.assertFalse(self.document.can_undo)

    def test_canceling_page_furniture_removal_keeps_the_existing_group(self):
        identifier = self.document.apply_page_furniture(spec(pages=[0, 1, 2, 3]))
        revision = self.document._revision
        undo_count = len(self.document._undo)
        progress = []

        def cancel_during_removal(value, total):
            progress.append((value, total))
            return value < 6

        with self.assertRaises(InterruptedError):
            self.document.remove_page_furniture(
                identifier, progress_callback=cancel_during_removal)

        self.assertEqual(progress, [(1, 8), (2, 8), (3, 8), (4, 8), (5, 8), (6, 8)])
        self.assertEqual([item["id"] for item in self.document.page_furniture_list()], [identifier])
        self.assertEqual(self.document._revision, revision)
        self.assertEqual(len(self.document._undo), undo_count)

    def test_preview_does_not_mutate_and_replaces_selected_group(self):
        identifier = self.document.apply_page_furniture(spec(pages=[0, 1]))
        revision = self.document._revision
        pix = self.document.preview_page_furniture(
            1, spec(label="预览版", header="预览页眉", footer="",
                    page_format="{page}", pages=[0, 1]),
            group_id=identifier, scale=.4,
        )
        self.assertGreater(pix.width, 0)
        self.assertEqual(self.document._revision, revision)
        self.assertTrue(self.document.dirty)
        self.assertEqual(self.document.page_furniture_list()[0]["label"], "合同页眉与页码")

    def test_invalid_scope_template_or_margin_leaves_document_unchanged(self):
        for value, message in (
            (spec(header="", footer="", page_format=""), "至少填写"),
            (spec(page_format="{unknown}"), "只支持"),
            (spec(start_number=0), "起始页码"),
            (spec(margin_x=300), "左右边距"),
            (spec(pages=[9]), "页码超出范围"),
        ):
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    self.document.apply_page_furniture(value)
                self.assertFalse(self.document.dirty)
                self.assertFalse(self.document.can_undo)
                self.assertEqual(self.document.page_furniture_list(), [])

    def test_dialog_scope_page_number_mode_preview_and_saved_group_edit(self):
        dialog = PageFurnitureDialog(self.document, 1, page_numbers=True)
        self.assertEqual(dialog.page_format.text(), "{page}")
        dialog.scope_mode.setCurrentText("自定义")
        dialog.page_range.setText("1-4")
        dialog.page_filter.setCurrentText("仅偶数页")
        dialog.start_number.setValue(5)
        dialog.page_format.setText("第 {page} 页 / {pages}")
        dialog.header_text.setText("检查报告")
        dialog.header_align.setCurrentText("居中")
        dialog.fontsize.setValue(12)
        result = dialog.specification()
        self.assertEqual(result["pages"], [1, 3])
        self.assertEqual(result["start_number"], 5)
        self.assertEqual(dialog.scope_mode.currentText(), "自定义")
        dialog._refresh_preview()
        self.assertFalse(dialog.before_preview.pixmap().isNull())
        self.assertFalse(dialog.after_preview.pixmap().isNull())
        self.assertFalse(self.document.dirty)
        identifier = self.document.apply_page_furniture(result)
        dialog._preview_timer.stop()
        dialog.deleteLater()
        self.app.processEvents()

        loaded = PageFurnitureDialog(self.document, 1)
        loaded.saved.setCurrentIndex(loaded.saved.findData(identifier))
        self.assertEqual(loaded.apply_button.text(), "更新设置")
        self.assertEqual(loaded.header_text.text(), "检查报告")
        loaded.footer_text.setText("保密")
        loaded._accept_valid()
        self.assertEqual(loaded.selected_group_id(), identifier)
        self.assertEqual(loaded.accepted_specification()["footer"], "保密")
        loaded.deleteLater()
        self.app.processEvents()

    def test_dialog_form_labels_align_across_settings_groups(self):
        dialog = PageFurnitureDialog(self.document)
        dialog.show()
        self.app.processEvents()
        forms = dialog.findChildren(QFormLayout)
        labels = []
        for form in forms:
            for row in range(form.rowCount()):
                item = form.itemAt(row, QFormLayout.ItemRole.LabelRole)
                if item is not None and isinstance(item.widget(), QLabel):
                    labels.append(item.widget())
        self.assertGreaterEqual(len(forms), 4)
        self.assertTrue(labels)
        self.assertEqual({label.width() for label in labels}, {labels[0].width()})
        self.assertGreaterEqual(labels[0].width(), 112)
        self.assertLess(dialog.start_number.width(), dialog.page_format.width())
        dialog._preview_timer.stop()
        dialog.close()
        dialog.deleteLater()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def test_main_window_routes_add_update_delete_and_undo(self):
        window = MainWindow()
        window.document = self.document
        window.page_number = 0
        value = spec(label="从主窗口应用", header="页眉来自主窗口", footer="",
                     page_format="{page}", pages=[0, 1])
        with patch.object(PageFurnitureDialog, "exec",
                          return_value=QDialog.DialogCode.Rejected):
            window.add_page_numbers()
        self.assertFalse(self.document.dirty)
        self.assertEqual(self.document.page_furniture_list(), [])
        with patch.object(PageFurnitureDialog, "exec",
                          return_value=QDialog.DialogCode.Accepted), \
             patch.object(PageFurnitureDialog, "accepted_specification", return_value=value), \
             patch.object(PageFurnitureDialog, "selected_group_id", return_value=None):
            window.add_page_numbers()
        identifier = self.document.page_furniture_list()[0]["id"]
        self.assertIn("页眉来自主窗口", self.document._document[0].get_text())
        furniture_text = next(item for item in self.document.editable_page_texts(0)
                              if item.get("group_id") == identifier)
        shown = self.document.display_rect(0, furniture_text["rect"])
        center = pdf.Point((shown.x0 + shown.x1) / 2, (shown.y0 + shown.y1) / 2)
        self.assertIsNone(window._page_text_at(center, 0))
        window._tool_mode = "edit"
        with patch("pdf_studio.ui.main_window.PageFurnitureDialog") as dialog_class:
            dialog_class.return_value.saved.findData.return_value = 3
            dialog_class.return_value.exec.return_value = QDialog.DialogCode.Rejected
            window._edit_object_at(center, 0)
            dialog_class.return_value.saved.setCurrentIndex.assert_called_once_with(3)
        with patch.object(PageFurnitureDialog, "exec", return_value=2), \
             patch.object(PageFurnitureDialog, "deleted_group_id", return_value=identifier):
            window.add_header_footer()
        self.assertEqual(self.document.page_furniture_list(), [])
        window.undo()
        self.assertEqual(self.document.page_furniture_list()[0]["id"], identifier)
        window.document = None
        window._recovery_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
