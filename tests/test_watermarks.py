"""Managed text-watermark workflows, persistence, preview and undo."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pymupdf as pdf
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from pdf_studio.core.document import PdfDocument
from pdf_studio.ui.localization import install_chinese_ui
from pdf_studio.ui.main_window import MainWindow
from pdf_studio.ui.watermark_dialog import WatermarkDialog


def make_spec(text="机密文件", pages=(0, 1, 2, 3), **changes):
    result = {
        "label": "内部资料",
        "text": text,
        "font": "黑体",
        "fontsize": 36,
        "color": [.2, .28, .4],
        "opacity": .3,
        "angle": -30,
        "placement": "居中",
        "all_pages": False,
        "page_filter": "全部页面",
        "pages": list(pages),
    }
    result.update(changes)
    return result


class WatermarkTest(unittest.TestCase):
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
            for index in range(4):
                page = raw.new_page(width=500, height=700)
                page.insert_text((60, 80), f"BASE PAGE {index + 1}", fontsize=18)
                if index == 2:
                    page.set_rotation(90)
            raw.save(self.path)
        self.document = PdfDocument(self.path)

    def tearDown(self):
        self.document.close()
        self.temp.cleanup()

    def test_watermark_preview_is_non_destructive_and_supports_rotation_and_opacity(self):
        revision = self.document._revision
        pix = self.document.preview_watermark(2, make_spec(pages=[2]), scale=.7)
        self.assertGreater(pix.width, 0)
        self.assertGreater(pix.height, 0)
        self.assertEqual(self.document._revision, revision)
        self.assertFalse(self.document.dirty)
        self.assertFalse(self.document.can_undo)

    def test_export_watermark_dialog_limits_scope_to_extracted_pages(self):
        dialog = WatermarkDialog(
            self.document, current_page=2, export_pages=[1, 2],
            initial_spec=make_spec("仅进入导出件", pages=[1, 2]),
        )
        dialog.fontsize.setValue(30)
        dialog.opacity.setValue(55)
        specification = dialog.specification()
        self.assertEqual(specification["pages"], [1, 2])
        self.assertFalse(specification["all_pages"])
        self.assertEqual(specification["page_filter"], "全部页面")
        self.assertEqual(specification["text"], "仅进入导出件")
        self.assertEqual(specification["fontsize"], 30)
        self.assertAlmostEqual(specification["opacity"], .55)
        dialog._refresh_preview()
        self.assertFalse(dialog.after_preview.pixmap().isNull())
        self.assertFalse(self.document.dirty)
        self.assertFalse(self.document.can_undo)
        dialog.deleteLater()
        self.app.processEvents()

    def test_watermark_dialog_layout_keeps_source_and_previews_readable(self):
        dialog = WatermarkDialog(self.document)
        dialog.show()
        self.app.processEvents()
        required_source_width = dialog.source_type.fontMetrics().horizontalAdvance("图片水印") + 32
        self.assertGreaterEqual(dialog.source_type.width(), required_source_width)
        self.assertGreaterEqual(dialog.source_type.view().minimumWidth(), 240)
        self.assertTrue(dialog.text.isVisible())
        self.assertFalse(dialog.image_path.isVisible())
        self.assertGreaterEqual(dialog.before_preview.width(), 300)
        self.assertGreaterEqual(dialog.after_preview.width(), 300)
        self.assertTrue(dialog.before_preview.isVisible())
        self.assertTrue(dialog.after_preview.isVisible())
        dialog.source_type.setCurrentIndex(dialog.source_type.findData("image"))
        self.app.processEvents()
        self.assertFalse(dialog.text.isVisible())
        self.assertTrue(dialog.image_path.isVisible())
        dialog.close()
        dialog.deleteLater()
        self.app.processEvents()

    def test_export_watermark_dialog_can_switch_empty_text_to_local_image(self):
        image = self._watermark_image()
        dialog = WatermarkDialog(
            self.document, export_pages=[0],
            initial_spec=make_spec("", pages=[0]),
        )
        self.assertFalse(dialog.apply_button.isEnabled())
        dialog.source_type.setCurrentIndex(1)
        dialog.image_path.setText(str(image))
        dialog._refresh_buttons()
        self.assertTrue(dialog.apply_button.isEnabled())
        specification = dialog.specification()
        self.assertEqual(specification["source_type"], "image")
        self.assertEqual(specification["pages"], [0])
        dialog.deleteLater()
        self.app.processEvents()

    def _watermark_image(self):
        path = self.root / "logo.png"
        pixmap = pdf.Pixmap(pdf.csRGB, (0, 0, 100, 60), False)
        for y in range(60):
            for x in range(100):
                pixmap.set_pixel(x, y, (220, 30, 50) if x < 50 else (30, 70, 230))
        pixmap.save(path)
        return path

    def test_image_watermark_reopens_updates_without_source_and_deletes_with_undo(self):
        path = self._watermark_image()
        spec = make_spec(text="", pages=[0, 2], source_type="image",
                         image_path=str(path), image_scale=40, overlay=False)
        before = self.document.render_page(0).samples
        identifier = self.document.apply_watermark(spec)
        self.assertNotEqual(self.document.render_page(0).samples, before)
        saved_path = self.root / "image-watermark.pdf"
        self.document.save(saved_path)
        path.unlink()
        with_document = PdfDocument(saved_path)
        try:
            item = with_document.watermark_list()[0]
            self.assertEqual(item["pages"], [0, 2])
            self.assertEqual(item["spec"]["source_type"], "image")
            self.assertFalse(item["spec"]["overlay"])
            self.assertTrue(item["spec"]["image_data"])
            updated = dict(item["spec"], pages=[1], all_pages=False,
                           angle=15, overlay=True, image_scale=30)
            with_document.apply_watermark(updated, watermark_id=identifier)
            self.assertEqual(with_document.watermark_list()[0]["pages"], [1])
            with_document.undo()
            self.assertEqual(with_document.watermark_list()[0]["pages"], [0, 2])
            with_document.redo()
            with_document.remove_watermark(identifier)
            self.assertEqual(with_document.watermark_list(), [])
            with_document.undo()
            self.assertEqual(with_document.watermark_list()[0]["pages"], [1])
        finally:
            with_document.close()

    def test_image_watermark_stays_upright_and_at_display_position_on_rotated_pages(self):
        path = self._watermark_image()
        for number, rotation in enumerate((0, 90, 180, 270)):
            self.document._document[number].set_rotation(rotation)
        self.document.apply_watermark(make_spec(
            text="", source_type="image", image_path=str(path),
            image_scale=40, opacity=1, angle=0, placement="上方"))
        for number in range(4):
            page = self.document._document[number]
            pix = self.document.render_page(number)
            x, y = round(page.rect.width / 2), round(page.rect.height * .24)
            for actual, expected in zip(pix.pixel(x - 25, y), (220, 30, 50)):
                self.assertAlmostEqual(actual, expected, delta=2)
            for actual, expected in zip(pix.pixel(x + 25, y), (30, 70, 230)):
                self.assertAlmostEqual(actual, expected, delta=2)

    def test_update_preview_removes_old_group_and_matches_applied_result(self):
        identifier = self.document.apply_watermark(make_spec(pages=[0], opacity=.7))
        updated = make_spec("更新预览", pages=[0], angle=0, opacity=.8)
        preview = self.document.preview_watermark(0, updated, watermark_id=identifier)
        self.document.apply_watermark(updated, watermark_id=identifier)
        self.assertEqual(preview.samples, self.document.render_page(0).samples)

    def test_image_edit_preserves_managed_watermark_and_page_text_streams(self):
        path = self._watermark_image()
        self.document.add_image(0, (50, 450, 200, 540), path)
        identifier = self.document.apply_watermark(make_spec(pages=[0]))
        text_id = self.document.add_styled_text(0, (50, 560, 260, 610), "Managed text")
        image = next(item for item in self.document.image_objects(0)
                     if abs(item["rect"].y0 - 450) < 1)
        self.document.move_image(0, image["xref"], image["rect"], (70, 450, 220, 540))
        self.assertEqual(len(self.document.editable_page_texts(0)), 1)
        self.document.remove_watermark(identifier)
        self.assertNotIn("机密文件", self.document._document[0].get_text())
        self.document.remove_page_text(0, text_id)
        self.assertNotIn("Managed text", self.document._document[0].get_text())
        self.assertEqual(len(self.document.image_objects(0)), 1)

    def test_text_watermark_lower_layer_is_hidden_by_opaque_background(self):
        page = self.document._document[0]
        page.draw_rect(page.rect, fill=(1, 1, 1), color=None)
        original = self.document.render_page(0).samples
        identifier = self.document.apply_watermark(make_spec(pages=[0], overlay=False))
        self.assertEqual(self.document.render_page(0).samples, original)
        self.document.apply_watermark(make_spec(pages=[0], overlay=True), watermark_id=identifier)
        self.assertNotEqual(self.document.render_page(0).samples, original)

    def test_image_watermark_lower_layer_respects_opaque_page_content(self):
        path = self._watermark_image()
        page = self.document._document[0]
        page.draw_rect(page.rect, fill=(1, 1, 1), color=None, overlay=True)
        original = self.document.render_page(0).samples
        identifier = self.document.apply_watermark(make_spec(
            text="", pages=[0], source_type="image", image_path=str(path),
            angle=0, opacity=1, overlay=False))
        self.assertEqual(self.document.render_page(0).samples, original)
        self.document.remove_watermark(identifier)
        self.document.apply_watermark(make_spec(
            text="", pages=[0], source_type="image", image_path=str(path),
            angle=0, opacity=1, overlay=True))
        self.assertNotEqual(self.document.render_page(0).samples, original)

    def test_image_watermark_dialog_loads_source_and_layer_after_reopen(self):
        path = self._watermark_image()
        dialog = WatermarkDialog(self.document)
        dialog.source_type.setCurrentIndex(1)
        dialog.image_path.setText(str(path))
        dialog.layer.setCurrentIndex(1)
        dialog.image_scale.setValue(30)
        dialog._refresh_preview()
        self.assertFalse(dialog.after_preview.pixmap().isNull())
        specification = dialog.specification()
        identifier = self.document.apply_watermark(specification)
        dialog._preview_timer.stop()
        dialog.deleteLater()
        self.app.processEvents()
        loaded = WatermarkDialog(self.document)
        loaded.saved.setCurrentIndex(loaded.saved.findData(identifier))
        self.assertEqual(loaded.source_type.currentData(), "image")
        self.assertEqual(loaded.layer.currentData(), False)
        loaded._refresh_preview()
        self.assertFalse(loaded.after_preview.pixmap().isNull())
        loaded._preview_timer.stop()
        loaded.deleteLater()
        self.app.processEvents()

    def test_add_watermark_applies_to_selected_pages_and_survives_reopen(self):
        page = self.document._document[0]
        page.add_text_annot((120, 130), "Keep regular note")
        page.insert_link({
            "kind": pdf.LINK_URI,
            "from": pdf.Rect(60, 150, 180, 170),
            "uri": "https://example.invalid/reference",
        })
        watermark_id = self.document.apply_watermark(
            make_spec(pages=[0, 2], angle=25, placement="上方", opacity=.42)
        )
        self.assertEqual(self.document.page_count, 4)
        self.assertTrue(self.document.dirty)
        self.assertEqual(len(self.document._undo), 1)
        items = self.document.watermark_list()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], watermark_id)
        self.assertEqual(items[0]["pages"], [0, 2])
        self.assertEqual(self.document._document[0].get_links()[0]["uri"],
                         "https://example.invalid/reference")
        self.assertEqual(self.document._document[0].first_annot.info["content"],
                         "Keep regular note")
        for number in (0, 2):
            spans = [span for block in self.document._document[number].get_text("dict")["blocks"]
                     for line in block.get("lines", ())
                     for span in line.get("spans", ())
                     if span.get("text") == "机密文件"]
            self.assertEqual(len(spans), 1)
            self.assertEqual(spans[0]["color"], 0x334766)
            self.assertAlmostEqual(spans[0]["alpha"], round(255 * .42), delta=1)
        for number in range(4):
            streams = [self.document._document.xref_stream(xref) or b""
                       for xref in self.document._document[number].get_contents()]
            tagged = [self.document._watermark_metadata_from_stream(stream)
                      for stream in streams]
            self.assertEqual(sum(bool(metadata) for metadata in tagged),
                             int(number in (0, 2)))

        output = self.root / "watermarked.pdf"
        self.document.save(output)
        reopened = PdfDocument(output)
        try:
            saved = reopened.watermark_list()
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0]["id"], watermark_id)
            self.assertEqual(saved[0]["text"], "机密文件")
            self.assertEqual(saved[0]["pages"], [0, 2])
            for number in (0, 2):
                self.assertIn("机密文件", reopened._document[number].get_text())
                self.assertGreater(reopened._document[number].get_pixmap().width, 0)
            self.assertEqual(reopened._document[0].get_links()[0]["uri"],
                             "https://example.invalid/reference")
            self.assertEqual(reopened._document[0].first_annot.info["content"],
                             "Keep regular note")
            reopened.apply_watermark(
                make_spec("更新后可删除", pages=[1, 3], placement="下方"),
                watermark_id=watermark_id,
            )
            updated = reopened.watermark_list()[0]
            self.assertEqual(updated["id"], watermark_id)
            self.assertEqual(updated["pages"], [1, 3])
            reopened.remove_watermark(watermark_id)
            self.assertEqual(reopened.watermark_list(), [])
            output_after_delete = self.root / "after-delete.pdf"
            reopened.save(output_after_delete)
            with pdf.open(output_after_delete) as cleaned:
                self.assertNotIn("更新后可删除", cleaned[1].get_text())
                self.assertEqual(cleaned[0].first_annot.info["content"],
                                 "Keep regular note")
        finally:
            reopened.close()

    def test_update_replaces_previous_pages_and_style_as_one_undoable_edit(self):
        watermark_id = self.document.apply_watermark(make_spec(pages=[0, 1]))
        self.document.apply_watermark(
            make_spec("仅偶数页", pages=[1, 3], page_filter="仅偶数页",
                      placement="下方", opacity=.7),
            watermark_id=watermark_id,
        )
        self.assertEqual(len(self.document._undo), 2)
        items = self.document.watermark_list()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], watermark_id)
        self.assertEqual(items[0]["text"], "仅偶数页")
        self.assertEqual(items[0]["pages"], [1, 3])
        self.assertEqual(len(self.document._document[1].get_xobjects()), 2)
        self.assertEqual(len(self.document._document[0].get_xobjects()), 0)
        self.document.undo()
        items = self.document.watermark_list()
        self.assertEqual(items[0]["text"], "机密文件")
        self.assertEqual(items[0]["pages"], [0, 1])
        self.document.redo()
        self.assertEqual(self.document.watermark_list()[0]["pages"], [1, 3])

    def test_remove_watermark_deletes_only_managed_group_and_undoes(self):
        first = self.document.apply_watermark(make_spec("第一层", pages=[0, 2]))
        second = self.document.apply_watermark(make_spec("第二层", pages=[1, 2]))
        page = self.document._document[0]
        page.add_text_annot((90, 120), "普通用户批注")
        self.document.remove_watermark(first)
        self.assertEqual([item["id"] for item in self.document.watermark_list()], [second])
        self.assertEqual(self.document._document[0].get_xobjects(), [])
        self.assertEqual(len(self.document._document[2].get_xobjects()), 2)
        self.assertIn("普通用户批注",
                      next(a for a in self.document._document[0].annots()
                           if a.type[1] == "Text").info["content"])
        self.document.undo()
        self.assertEqual({item["id"] for item in self.document.watermark_list()}, {first, second})
        self.document.redo()
        self.assertEqual([item["id"] for item in self.document.watermark_list()], [second])

    def test_canceling_bulk_watermark_apply_rolls_back_all_pages(self):
        progress = []

        def cancel_after_two_pages(value, total):
            progress.append((value, total))
            return value < 2

        with self.assertRaises(InterruptedError):
            self.document.apply_watermark(
                make_spec(pages=[0, 1, 2, 3]),
                progress_callback=cancel_after_two_pages,
            )

        self.assertEqual(progress, [(1, 4), (2, 4)])
        self.assertEqual(self.document.watermark_list(), [])
        self.assertFalse(self.document.dirty)
        self.assertFalse(self.document.can_undo)

    def test_canceling_watermark_removal_keeps_the_existing_group(self):
        identifier = self.document.apply_watermark(make_spec(pages=[0, 1, 2, 3]))
        revision = self.document._revision
        undo_count = len(self.document._undo)
        progress = []

        def cancel_during_removal(value, total):
            progress.append((value, total))
            return value < 6

        with self.assertRaises(InterruptedError):
            self.document.remove_watermark(
                identifier, progress_callback=cancel_during_removal)

        self.assertEqual(progress, [(1, 8), (2, 8), (3, 8), (4, 8), (5, 8), (6, 8)])
        self.assertEqual([item["id"] for item in self.document.watermark_list()], [identifier])
        self.assertEqual(self.document._revision, revision)
        self.assertEqual(len(self.document._undo), undo_count)

    def test_invalid_watermark_fails_before_document_changes(self):
        for spec, expected in (
            (make_spec(text=""), "请输入水印文字"),
            (make_spec(pages=[]), "符合奇偶页条件"),
            (make_spec(pages=[9]), "页码超出范围"),
            (make_spec(opacity=0), "不透明度"),
            (make_spec(angle=120), "角度"),
        ):
            with self.subTest(expected=expected):
                with self.assertRaisesRegex(ValueError, expected):
                    self.document.apply_watermark(spec)
                self.assertFalse(self.document.dirty)
                self.assertFalse(self.document.can_undo)
                self.assertEqual(self.document.watermark_list(), [])

    def test_layer_render_failure_rolls_back_all_pages(self):
        spec = make_spec(text="审" * 200, pages=[0, 1, 2, 3], fontsize=144)
        with self.assertRaisesRegex(ValueError, "过多|超出"):
            self.document.apply_watermark(spec)
        self.assertEqual(self.document.page_count, 4)
        self.assertFalse(self.document.dirty)
        self.assertFalse(self.document.can_undo)
        self.assertEqual(self.document.watermark_list(), [])

    def test_all_pages_option_respects_odd_even_filter(self):
        watermark_id = self.document.apply_watermark(make_spec(
            pages=[0, 2], all_pages=True, page_filter="仅奇数页",
        ))
        item = next(value for value in self.document.watermark_list()
                    if value["id"] == watermark_id)
        self.assertEqual(item["pages"], [0, 2])
        self.assertEqual(item["spec"]["page_filter"], "仅奇数页")

    def test_dialog_builds_page_filter_update_spec_and_preview(self):
        dialog = WatermarkDialog(self.document, 2)
        self.assertTrue(dialog.all_pages.isChecked())
        self.assertFalse(dialog.page_range.isEnabled())
        dialog.text.setText("审核副本")
        dialog.all_pages.setChecked(False)
        dialog.page_range.setText("1-4")
        dialog.page_filter.setCurrentText("仅奇数页")
        dialog.font.setCurrentText("宋体")
        dialog.fontsize.setValue(48)
        dialog.angle.setValue(15)
        dialog.placement.setCurrentText("下方")
        dialog.opacity.setValue(40)
        spec = dialog.specification()
        self.assertEqual(spec["pages"], [0, 2])
        self.assertEqual(spec["text"], "审核副本")
        self.assertEqual(spec["font"], "宋体")
        self.assertEqual(spec["fontsize"], 48)
        self.assertEqual(spec["angle"], 15)
        self.assertEqual(spec["placement"], "下方")
        self.assertAlmostEqual(spec["opacity"], .4)
        dialog._refresh_preview()
        self.assertFalse(dialog.before_preview.pixmap().isNull())
        self.assertFalse(dialog.after_preview.pixmap().isNull())
        self.assertLessEqual(dialog.after_preview.pixmap().width(),
                             dialog.after_preview.width() - 16)
        self.assertLessEqual(dialog.after_preview.pixmap().height(),
                             dialog.after_preview.height() - 16)
        self.assertFalse(self.document.dirty)

        watermark_id = self.document.apply_watermark(spec)
        dialog.deleteLater()
        self.app.processEvents()
        saved = WatermarkDialog(self.document, 0)
        saved.saved.setCurrentIndex(saved.saved.findData(watermark_id))
        self.assertEqual(saved.apply_button.text(), "更新水印")
        self.assertTrue(saved.delete_button.isEnabled())
        self.assertEqual(saved.text.text(), "审核副本")
        saved.text.setText("更新后的文字")
        saved._accept_valid()
        self.assertEqual(saved.accepted_specification()["text"], "更新后的文字")
        self.assertEqual(saved.selected_watermark_id(), watermark_id)
        saved.deleteLater()
        self.app.processEvents()

    def test_main_window_applies_and_deletes_watermark_from_dialog(self):
        window = MainWindow()
        window.document = self.document
        window.page_number = 1
        spec = make_spec("来自主窗口", pages=[1, 3])
        with patch.object(WatermarkDialog, "exec",
                          return_value=QDialog.DialogCode.Accepted), \
             patch.object(WatermarkDialog, "accepted_specification", return_value=spec), \
             patch.object(WatermarkDialog, "selected_watermark_id", return_value=None):
            window.add_watermark()
        watermark_id = self.document.watermark_list()[0]["id"]
        self.assertEqual(self.document.watermark_list()[0]["pages"], [1, 3])

        with patch.object(WatermarkDialog, "exec", return_value=2), \
             patch.object(WatermarkDialog, "deleted_watermark_id", return_value=watermark_id):
            window.add_watermark()
        self.assertEqual(self.document.watermark_list(), [])
        window.undo()
        self.assertEqual(self.document.watermark_list()[0]["id"], watermark_id)
        window.document = None
        window._recovery_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_canceling_main_window_watermark_progress_keeps_document_unchanged(self):
        window = MainWindow()
        window.document = self.document
        specification = make_spec(pages=[0, 1])

        class Progress:
            def __init__(self):
                self.closed = False

            def setWindowTitle(self, _value): pass
            def setWindowModality(self, _value): pass
            def setMinimumDuration(self, _value): pass
            def setAutoClose(self, _value): pass
            def setAutoReset(self, _value): pass
            def setMinimumWidth(self, _value): pass
            def setStyleSheet(self, _value): pass
            def setRange(self, _minimum, _maximum): pass
            def setLabelText(self, _value): pass
            def setValue(self, _value): pass
            def wasCanceled(self): return True
            def close(self): self.closed = True
            def deleteLater(self): pass

        progress = Progress()
        with patch.object(WatermarkDialog, "exec",
                          return_value=QDialog.DialogCode.Accepted), \
             patch.object(WatermarkDialog, "accepted_specification",
                          return_value=specification), \
             patch.object(WatermarkDialog, "selected_watermark_id",
                          return_value=None), \
             patch("pdf_studio.ui.main_window.QProgressDialog",
                   return_value=progress):
            window.add_watermark()

        self.assertTrue(progress.closed)
        self.assertEqual(self.document.watermark_list(), [])
        self.assertFalse(self.document.dirty)
        self.assertFalse(self.document.can_undo)
        self.assertIn("已取消", window.status_message.text())
        window.document = None
        window._recovery_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
