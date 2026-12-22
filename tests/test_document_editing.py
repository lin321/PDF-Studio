"""Core regression checks for direct PDF content edits and local workflows."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf as pdf
from PySide6.QtWidgets import QApplication

from pdf_studio.core.document import PdfDocument


class DocumentEditingTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / "source.pdf"
        self._make_source(self.source)

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    def _make_source(path):
        pix = pdf.Pixmap(pdf.csRGB, (0, 0, 20, 20), False)
        pix.clear_with(0xE03020)
        image_path = path.with_name("source.png")
        pix.save(image_path)
        with pdf.open() as doc:
            page = doc.new_page(width=500, height=700)
            page.insert_text((70, 100), "Replace this title", fontsize=18, color=(1, 0, 0))
            page.insert_text((70, 150), "Keep this text", fontsize=12)
            page.insert_text((340, 100), "Right-side content", fontsize=12)
            page.insert_image((70, 200, 180, 310), filename=str(image_path))
            doc.save(path)
        image_path.unlink()

    def test_replace_existing_text_preserves_style_and_is_undoable(self):
        doc = PdfDocument(self.source)
        spans = doc.editable_text_spans(0)
        self.assertEqual(spans[0]["text"], "Replace this title")
        self.assertEqual(spans[0]["size"], 18)
        doc.replace_text_span(0, 0, "Updated title")
        page = doc._document[0]
        self.assertIn("Updated title", page.get_text())
        self.assertNotIn("Replace this title", page.get_text())
        updated = [s for s in doc.editable_text_spans(0) if "Updated" in s["text"]][0]
        self.assertAlmostEqual(updated["size"], 18, delta=.1)
        self.assertEqual(updated["color"], 0xFF0000)
        doc.undo()
        self.assertIn("Replace this title", doc._document[0].get_text())
        doc.redo()
        self.assertIn("Updated title", doc._document[0].get_text())
        doc.close()

    def test_cancelled_bad_text_replacement_rolls_back(self):
        doc = PdfDocument(self.source)
        with self.assertRaises(ValueError):
            doc.replace_text_span(0, 0, "A replacement string intentionally much wider than the source text box" * 5, 72)
        self.assertIn("Replace this title", doc._document[0].get_text())
        self.assertFalse(doc.can_undo)
        doc.close()

    def test_annotation_list_remove_and_undo(self):
        doc = PdfDocument(self.source)
        rects = doc.search("Keep this text")[0][1]
        doc.annotate(0, "highlight", rect=rects[0])
        entries = doc.annotation_list()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["kind"], "Highlight")
        doc.remove_annotations(entries)
        self.assertEqual(doc.annotation_list(), [])
        doc.undo()
        self.assertEqual(len(doc.annotation_list()), 1)
        doc.close()

    def test_freetext_annotation_is_selectable_undoable_and_survives_reopen(self):
        doc = PdfDocument(self.source)
        revision = doc._revision
        preview = doc.preview_freetext_annotation(
            0, pdf.Rect(220, 360, 450, 425), "Review note 中文", fontsize=16,
            color=(.15, .25, .4))
        self.assertGreater(preview.width, 0)
        self.assertEqual(doc._revision, revision)
        self.assertFalse(doc.can_undo)
        doc.add_freetext_annotation(0, pdf.Rect(220, 360, 450, 425),
                                   "Review note 中文", fontsize=16,
                                   color=(.15, .25, .4))
        annotations = doc.annotation_list()
        self.assertEqual(len(annotations), 1)
        self.assertEqual(annotations[0]["kind"], "FreeText")
        self.assertIn("Review note 中文", doc._document[0].get_text())
        output = self.root / "freetext.pdf"
        doc.save(output)
        with pdf.open(output) as reopened:
            self.assertIn("Review note 中文", reopened[0].get_text())
            self.assertEqual(len(list(reopened[0].annots())), 1)
        with_doc = PdfDocument(output)
        existing = with_doc.editable_freetext_annotations(0)
        self.assertEqual(len(existing), 1)
        self.assertEqual(existing[0]["fontsize"], 16)
        with_doc.add_freetext_annotation(0, existing[0]["rect"], "Updated note", 14,
                                         replace_xref=existing[0]["xref"])
        self.assertEqual(len(with_doc.annotation_list()), 1)
        self.assertNotIn("Review note", with_doc._document[0].get_text())
        self.assertIn("Updated note", with_doc._document[0].get_text())
        with_doc.undo()
        self.assertIn("Review note 中文", with_doc._document[0].get_text())
        with_doc.close()
        doc.undo()
        self.assertEqual(doc.annotation_list(), [])
        doc.close()

    def test_rotated_freetext_preview_keeps_text_upright(self):
        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        for rotation in (90, 270):
            with self.subTest(rotation=rotation):
                source = self.root / f"rotated-annotation-{rotation}.pdf"
                with pdf.open() as raw:
                    page = raw.new_page(width=800, height=600)
                    page.set_rotation(rotation)
                    raw.save(source)
                doc = PdfDocument(source)
                self.addCleanup(doc.close)
                displayed = pdf.Rect(100, 180, 500, 330)
                rect = doc.page_rect(0, displayed)
                preview = doc.preview_freetext_annotation(
                    0, rect, "测试系统", fontsize=30, color=(.75, .02, .03),
                    font_family="系统字体", bold=True, fill_color=(1, .93, .6))
                doc.add_freetext_annotation(
                    0, rect, "测试系统", fontsize=30, color=(.75, .02, .03),
                    font_family="系统字体", bold=True, fill_color=(1, .93, .6))
                committed = doc._document[0].get_pixmap(
                    matrix=pdf.Matrix(1, 1), clip=displayed, alpha=False, annots=True)
                output = self.root / f"rotated-annotation-output-{rotation}.pdf"
                doc.save(output)
                with pdf.open(output) as saved:
                    persisted = saved[0].get_pixmap(
                        matrix=pdf.Matrix(1, 1), clip=displayed, alpha=False, annots=True)
                self.assertEqual(preview.samples, committed.samples)
                self.assertEqual(preview.samples, persisted.samples)
                for pixmap in (preview, committed, persisted):
                    row_width = pixmap.width * pixmap.n
                    top = bottom = 0
                    for y in range(pixmap.height):
                        count = sum(1 for x in range(pixmap.width)
                                    if pixmap.samples[y * row_width + x * pixmap.n] > 100
                                    and pixmap.samples[y * row_width + x * pixmap.n + 1] < 100
                                    and pixmap.samples[y * row_width + x * pixmap.n + 2] < 100)
                        if y < pixmap.height // 3:
                            top += count
                        elif y >= pixmap.height * 2 // 3:
                            bottom += count
                    self.assertGreater(top, 0)
                    self.assertGreater(top, bottom * 3)

    def test_styled_freetext_preview_commit_undo_and_reopen(self):
        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        doc = PdfDocument(self.source)
        self.addCleanup(doc.close)
        rect = pdf.Rect(220, 360, 450, 425)
        before = doc._revision
        preview = doc.preview_freetext_annotation(
            0, rect, "样式批注 Styled", fontsize=16, color=(.55, .1, .25),
            align=1, font_family="系统字体", bold=True, italic=True,
            fill_color=(.94, .86, .48))
        self.assertGreater(preview.width, 0)
        self.assertEqual(doc._revision, before)
        self.assertFalse(doc.can_undo)
        rendered_preview = preview.samples

        doc.add_freetext_annotation(
            0, rect, "样式批注 Styled", fontsize=16, color=(.55, .1, .25),
            align=1, font_family="系统字体", bold=True, italic=True,
            fill_color=(.94, .86, .48))
        self.assertEqual(doc._revision, before + 1)
        self.assertEqual(len(doc.annotation_list()), 1)
        annotation = doc.editable_freetext_annotations(0)[0]
        self.assertEqual(annotation["font_family"], "系统字体")
        self.assertTrue(annotation["bold"])
        self.assertTrue(annotation["italic"])
        self.assertEqual(annotation["fill_color"], (.94, .86, .48))
        saved_annot = next(doc._document[0].annots())
        self.assertEqual(tuple(round(channel, 2)
                                   for channel in saved_annot.colors["stroke"]),
                         (.94, .86, .48))
        self.assertIn("样式批注 Styled", doc._document[0].get_text())
        live = doc._document[0].get_pixmap(alpha=False)
        x, y = 435, 416
        offset = (y * live.width + x) * live.n
        for actual, expected in zip(live.samples[offset:offset + 3], (240, 219, 122)):
            self.assertLessEqual(abs(actual - expected), 1)

        output = self.root / "styled-freetext.pdf"
        doc.save(output)
        with pdf.open(output) as reopened:
            page = reopened[0]
            self.assertIn("样式批注 Styled", page.get_text())
            item = next(page.annots())
            self.assertEqual(item.type[1], "FreeText")
            self.assertEqual(tuple(round(channel, 2) for channel in item.colors["stroke"]),
                             (.94, .86, .48))
            persisted = page.get_pixmap(alpha=False)
            offset = (y * persisted.width + x) * persisted.n
            self.assertEqual(tuple(persisted.samples[offset:offset + 3]),
                             tuple(live.samples[offset:offset + 3]))
        restored = PdfDocument(output)
        self.addCleanup(restored.close)
        properties = restored.editable_freetext_annotations(0)[0]
        self.assertTrue(properties["bold"])
        self.assertTrue(properties["italic"])
        self.assertEqual(properties["fill_color"], (.94, .86, .48))

        doc.undo()
        self.assertEqual(doc.annotation_list(), [])
        doc.redo()
        self.assertEqual(len(doc.annotation_list()), 1)
        self.assertEqual(rendered_preview, preview.samples)

    def test_freetext_properties_keep_rich_appearance_and_transparency(self):
        QApplication.instance() or QApplication([])
        doc = PdfDocument(self.source)
        self.addCleanup(doc.close)
        rect = pdf.Rect(220, 360, 450, 425)
        doc.add_freetext_annotation(
            0, rect, "Property update preserves style", fontsize=16,
            color=(.55, .1, .25), bold=True, italic=True,
            fill_color=(1.0, .8, .2))
        annotation = doc.editable_freetext_annotations(0)[0]
        before = doc._document[0].get_pixmap(alpha=False).pixel(430, 420)
        doc.update_annotation(0, annotation["xref"], {
            "stroke": (.2, .3, .4), "fill": None, "opacity": .5,
            "width": 1.5, "author": "Proofreader", "content": "",
        })
        updated = doc.editable_freetext_annotations(0)[0]
        after = doc._document[0].get_pixmap(alpha=False).pixel(430, 420)
        self.assertEqual(updated["text"], "Property update preserves style")
        self.assertEqual(updated["fill_color"], (1.0, .8, .2))
        self.assertTrue(updated["bold"])
        self.assertTrue(updated["italic"])
        self.assertAlmostEqual(updated["opacity"], .5, delta=.01)
        self.assertNotEqual(before, after)
        self.assertEqual(doc.annotation_properties(0, annotation["xref"])["author"],
                         "Proofreader")
        doc.undo()
        undone = doc.editable_freetext_annotations(0)[0]
        self.assertTrue(undone["bold"])
        self.assertTrue(undone["italic"])
        self.assertEqual(undone["fill_color"], (1.0, .8, .2))
        self.assertAlmostEqual(undone["opacity"], 1.0, delta=.01)
        self.assertEqual(doc.annotation_properties(0, undone["xref"])["author"], "")
        doc.redo()
        redone = doc.editable_freetext_annotations(0)[0]
        self.assertTrue(redone["bold"])
        self.assertTrue(redone["italic"])
        self.assertEqual(redone["fill_color"], (1.0, .8, .2))
        self.assertAlmostEqual(redone["opacity"], .5, delta=.01)
        self.assertEqual(doc.annotation_properties(0, redone["xref"])["author"],
                         "Proofreader")

        output = self.root / "styled-freetext-properties.pdf"
        doc.save(output)
        reopened = PdfDocument(output)
        self.addCleanup(reopened.close)
        restored = reopened.editable_freetext_annotations(0)[0]
        self.assertTrue(restored["bold"])
        self.assertTrue(restored["italic"])
        self.assertEqual(restored["fill_color"], (1.0, .8, .2))
        self.assertAlmostEqual(restored["opacity"], .5, delta=.01)
        self.assertEqual(reopened.annotation_properties(0, restored["xref"])["author"],
                         "Proofreader")

        reopened.add_freetext_annotation(
            0, restored["rect"], "Edited content with same styles",
            restored["fontsize"], restored["color"], restored["align"],
            replace_xref=restored["xref"], font_family=restored["font_family"],
            bold=restored["bold"], italic=restored["italic"],
            fill_color=restored["fill_color"])
        edited = reopened.editable_freetext_annotations(0)[0]
        self.assertEqual(edited["text"], "Edited content with same styles")
        self.assertEqual(edited["fill_color"], (1.0, .8, .2))
        self.assertTrue(edited["bold"])
        self.assertTrue(edited["italic"])
        self.assertAlmostEqual(edited["opacity"], .5, delta=.01)
        self.assertEqual(reopened.annotation_properties(0, edited["xref"])["author"],
                         "Proofreader")

        reopened.undo()
        self.assertEqual(reopened.editable_freetext_annotations(0)[0]["text"],
                         "Property update preserves style")
        reopened.redo()
        reopened.save(output)
        final = PdfDocument(output)
        self.addCleanup(final.close)
        saved_style = final.editable_freetext_annotations(0)[0]
        self.assertEqual(saved_style["text"], "Edited content with same styles")
        self.assertEqual(saved_style["fill_color"], (1.0, .8, .2))
        self.assertAlmostEqual(saved_style["opacity"], .5, delta=.01)

    def test_invalid_freetext_annotation_does_not_create_undo_record(self):
        doc = PdfDocument(self.source)
        with self.assertRaises(ValueError):
            doc.add_freetext_annotation(0, pdf.Rect(20, 20, 21, 21), "x")
        with self.assertRaisesRegex(ValueError, "超出"):
            doc.add_freetext_annotation(0, pdf.Rect(20, 20, 50, 45), "A long note " * 50)
        self.assertEqual(doc.annotation_list(), [])
        self.assertFalse(doc.can_undo)
        doc.close()

    def test_image_replacement_and_deletion(self):
        doc = PdfDocument(self.source)
        objects = doc.image_objects(0)
        self.assertEqual(len(objects), 1)
        new_pix = pdf.Pixmap(pdf.csRGB, (0, 0, 30, 15), False)
        new_pix.clear_with(0x2070D0)
        replacement = self.root / "replacement.png"
        new_pix.save(replacement)
        original_rect = objects[0]["rect"]
        doc.replace_image(0, objects[0]["xref"], original_rect, replacement)
        self.assertEqual(len(doc.image_objects(0)), 1)
        doc.undo()
        self.assertEqual(len(doc.image_objects(0)), 1)
        moved = original_rect + (35, 45, 35, 45)
        doc.move_image(0, doc.image_objects(0)[0]["xref"], original_rect, moved)
        current = doc.image_objects(0)
        self.assertEqual(len(current), 1)
        self.assertAlmostEqual(current[0]["rect"].x0, moved.x0, delta=1)
        doc.undo()
        doc.delete_image(0, doc.image_objects(0)[0]["xref"], original_rect)
        self.assertEqual(len(doc.image_objects(0)), 0)
        doc.undo()
        self.assertEqual(len(doc.image_objects(0)), 1)
        doc.close()

    def test_metadata_and_local_save_copy(self):
        doc = PdfDocument(self.source)
        doc.set_metadata(title="Local title", author="Tester")
        self.assertEqual(doc.metadata["title"], "Local title")
        copy = self.root / "copy.pdf"
        doc.save(copy)
        self.assertEqual(doc.path, copy.resolve())
        self.assertFalse(doc.dirty)
        with pdf.open(copy) as reopened:
            self.assertEqual(reopened.metadata["author"], "Tester")
        doc.close()

    def test_save_keeps_undo_history_and_marks_document_clean(self):
        doc = PdfDocument(self.source)
        doc.set_metadata(title="Saved state")
        doc.save()
        self.assertFalse(doc.dirty)
        self.assertTrue(doc.can_undo)
        doc.undo()
        self.assertTrue(doc.dirty)
        self.assertNotEqual(doc.metadata["title"], "Saved state")
        doc.close()

    def test_embedded_attachment_add_extract_delete_and_undo(self):
        doc = PdfDocument(self.source)
        payload = self.root / "notes.txt"
        payload.write_text("offline attachment", encoding="utf-8")
        doc.add_embedded_file(payload)
        self.assertEqual(doc.embedded_files()[0]["name"], "notes.txt")
        self.assertEqual(doc.extract_embedded_file("notes.txt"), b"offline attachment")
        doc.delete_embedded_file("notes.txt")
        self.assertEqual(doc.embedded_files(), [])
        doc.undo()
        self.assertEqual(doc.extract_embedded_file("notes.txt"), b"offline attachment")
        doc.close()

    def test_split_page_preserves_content_in_two_crops_and_is_undoable(self):
        doc = PdfDocument(self.source)
        original_count = doc.page_count
        original_width, original_height = doc.page_size(0)
        first, second = doc.split_page(0, "vertical")
        self.assertEqual((first, second), (0, 1))
        self.assertEqual(doc.page_count, original_count + 1)
        self.assertAlmostEqual(doc.page_size(0)[0], original_width / 2, delta=1)
        self.assertAlmostEqual(doc.page_size(1)[0], original_width / 2, delta=1)
        self.assertIn("Replace", doc._document[0].get_text())
        self.assertIn("Right-side content", doc._document[1].get_text())
        doc.undo()
        self.assertEqual(doc.page_count, original_count)
        self.assertAlmostEqual(doc.page_size(0)[0], original_width, delta=1)
        doc.redo()
        self.assertEqual(doc.page_count, original_count + 1)
        output = self.root / "split.pdf"
        doc.save(output)
        with pdf.open(output) as reopened:
            self.assertEqual(reopened.page_count, original_count + 1)
        doc.close()

    def test_split_page_uses_requested_position_and_preserves_it_after_reopen(self):
        doc = PdfDocument(self.source)
        doc.split_page(0, "vertical", 0.4)
        self.assertAlmostEqual(doc.page_size(0)[0], 200, delta=1)
        self.assertAlmostEqual(doc.page_size(1)[0], 300, delta=1)
        self.assertIn("Replace this title", doc._document[0].get_text())
        self.assertIn("Right-side content", doc._document[1].get_text())
        output = self.root / "split-at-40-percent.pdf"
        doc.save(output)
        with pdf.open(output) as reopened:
            self.assertEqual(reopened.page_count, 2)
            self.assertAlmostEqual(reopened[0].rect.width, 200, delta=1)
            self.assertAlmostEqual(reopened[1].rect.width, 300, delta=1)
            self.assertIn("Replace this title", reopened[0].get_text())
            self.assertIn("Right-side content", reopened[1].get_text())
        doc.undo()
        self.assertEqual(doc.page_count, 1)
        doc.redo()
        self.assertEqual(doc.page_count, 2)
        doc.close()

    def test_split_page_supports_horizontal_position_and_rejects_invalid_ratios(self):
        doc = PdfDocument(self.source)
        with self.assertRaises(ValueError):
            doc.split_page(0, "horizontal", 0)
        with self.assertRaises(ValueError):
            doc.split_page(0, "horizontal", 1.1)
        self.assertEqual(doc.page_count, 1)
        self.assertFalse(doc.can_undo)
        doc.split_page(0, "horizontal", 0.35)
        self.assertAlmostEqual(doc.page_size(0)[1], 245, delta=1)
        self.assertAlmostEqual(doc.page_size(1)[1], 455, delta=1)
        self.assertIn("Replace this title", doc._document[0].get_text())
        self.assertIn("Right-side content", doc._document[0].get_text())
        doc.close()

    def test_split_page_follows_visible_direction_when_rotated(self):
        source = self.root / "rotated.pdf"
        with pdf.open() as raw:
            page = raw.new_page(width=600, height=800)
            page.insert_text((80, 100), "VISIBLE TOP")
            page.insert_text((80, 700), "VISIBLE BOTTOM")
            page.set_rotation(90)
            raw.save(source)
        doc = PdfDocument(source)
        doc.split_page(0, "vertical")
        self.assertIn("VISIBLE BOTTOM", doc._document[0].get_text())
        self.assertNotIn("VISIBLE TOP", doc._document[0].get_text())
        self.assertIn("VISIBLE TOP", doc._document[1].get_text())
        self.assertNotIn("VISIBLE BOTTOM", doc._document[1].get_text())
        doc.close()

    def test_grid_split_places_annotations_widgets_and_text_once_and_remaps_navigation(self):
        source = self.root / "grid-split.pdf"
        output = self.root / "grid-split-output.pdf"
        with pdf.open() as raw:
            source_page = raw.new_page(width=600, height=800)
            for point, text in [((80, 100), "TOP LEFT"), ((380, 100), "TOP RIGHT"),
                                ((80, 600), "BOTTOM LEFT"), ((380, 600), "BOTTOM RIGHT")]:
                source_page.insert_text(point, text)
            for point, text in [((100, 130), "left note"), ((400, 130), "right note"),
                                ((100, 530), "lower left"), ((400, 530), "lower right")]:
                source_page.add_text_annot(pdf.Point(point), text)
            for position, name in [((60, 200), "left_field"), ((360, 200), "right_field")]:
                widget = pdf.Widget()
                widget.field_name = name
                widget.field_type = pdf.PDF_WIDGET_TYPE_TEXT
                widget.rect = pdf.Rect(*position, position[0] + 140, position[1] + 32)
                widget.field_value = name
                source_page.add_widget(widget)
            raw.new_page(width=600, height=800)
            raw[1].insert_link({"kind": pdf.LINK_GOTO, "from": pdf.Rect(30, 50, 120, 85),
                               "page": 0, "to": pdf.Point(100, 100)})
            raw[1].insert_link({"kind": pdf.LINK_GOTO, "from": pdf.Rect(30, 100, 120, 135),
                               "page": 0, "to": pdf.Point(500, 100)})
            raw.set_toc([[1, "Left destination", 1,
                          {"kind": pdf.LINK_GOTO, "page": 0, "to": pdf.Point(100, 100)}],
                         [1, "Right destination", 1,
                          {"kind": pdf.LINK_GOTO, "page": 0, "to": pdf.Point(500, 100)}]])
            raw.save(source)
        document = PdfDocument(source)
        page = document._document[0]
        page.insert_text((400, 700), "managed right footer")
        stream = page.get_contents()[-1]
        values = {"id": "footer-test", "rect": [380, 680, 520, 710],
                  "text": "managed right footer", "fontsize": 12, "family": "test"}
        import base64
        import json
        marker = base64.b64encode(json.dumps(values).encode())
        document._document.update_stream(stream,
                                         b"%PDFStudioText:" + marker + b"\n"
                                         + document._document.xref_stream(stream))
        document.split_page_grid(0, [.5], [.5])
        self.assertEqual(document.page_count, 5)
        self.assertEqual([(item["page"], item["content"]) for item in document.annotation_list()], [
            (0, "left note"), (1, "right note"), (2, "lower left"), (3, "lower right")])
        self.assertEqual([(item["page"], item["name"]) for item in document.form_fields()], [
            (0, "left_field"), (1, "right_field")])
        self.assertEqual(document.editable_page_texts(3)[0]["text"], "managed right footer")
        self.assertFalse(document.editable_page_texts(0))
        toc = document._document.get_toc(simple=False)
        self.assertEqual([item[3]["page"] for item in toc], [0, 1])
        incoming = document._document[4].get_links()
        self.assertEqual([item["page"] for item in incoming], [0, 1])
        self.assertEqual([(item["page"], item["to"]) for item in incoming],
                         [(0, pdf.Point(100, 100)), (1, pdf.Point(200, 100))])

        document.undo()
        self.assertEqual(document.page_count, 2)
        self.assertEqual(len(document.annotation_list()), 4)
        self.assertEqual(len(document.form_fields()), 2)
        document.redo()
        document.save(output)
        document.close()
        reopened = PdfDocument(output)
        self.assertEqual(reopened.page_count, 5)
        self.assertEqual([item["page"] for item in reopened._document[4].get_links()], [0, 1])
        self.assertEqual([item[3]["page"] for item in reopened._document.get_toc(simple=False)], [0, 1])
        self.assertEqual(len(reopened.annotation_list()), 4)
        self.assertEqual(len(reopened.form_fields()), 2)
        reopened.close()

    def test_grid_split_keeps_reply_annotations_with_their_parent(self):
        source = self.root / "split-parent-popup.pdf"
        with pdf.open() as raw:
            page = raw.new_page(width=500, height=700)
            anchor = page.add_text_annot(pdf.Point(240, 300), "crosses seam")
            page.add_text_annot(pdf.Point(380, 300), "reply").set_irt_xref(anchor.xref)
            page.first_annot.update()
            raw.save(source)
        document = PdfDocument(source)
        document.split_page_grid(0, [.5])
        self.assertEqual(document.page_count, 2)
        self.assertEqual(len(document._document[0].annot_xrefs()), 4)
        self.assertFalse(document._document[1].annot_xrefs())
        document.close()

    def test_grid_split_maps_bookmarks_and_links_after_page_rotation(self):
        for rotation, target, expected in [(0, (500, 100), 1), (90, (100, 100), 1),
                                           (180, (500, 700), 0), (270, (500, 100), 0)]:
            with self.subTest(rotation=rotation):
                source = self.root / f"rotated-navigation-{rotation}.pdf"
                with pdf.open() as raw:
                    page = raw.new_page(width=600, height=800)
                    page.insert_text((100, 100), "Left destination")
                    page.insert_text((500, 100), "Right destination")
                    page.set_rotation(rotation)
                    raw.new_page(width=600, height=800)
                    raw[1].insert_link({"kind": pdf.LINK_GOTO, "from": pdf.Rect(20, 20, 60, 60),
                                        "page": 0, "to": pdf.Point(*target)})
                    raw.set_toc([[1, "rotated target", 1,
                                  {"kind": pdf.LINK_GOTO, "page": 0,
                                   "to": pdf.Point(*target)}]])
                    raw.save(source)
                document = PdfDocument(source)
                document.split_page_grid(0, [.5])
                self.assertEqual(document._document[2].get_links()[0]["page"], expected)
                self.assertEqual(document._document.get_toc(simple=False)[0][3]["page"], expected)
                document.save()
                document.close()
                reopened = PdfDocument(source)
                self.assertEqual(reopened._document[2].get_links()[0]["page"], expected)
                self.assertEqual(reopened._document.get_toc(simple=False)[0][3]["page"], expected)
                reopened.close()

    def test_page_size_uses_displayed_orientation_and_survives_undo_redo_and_save(self):
        source = self.root / "rotated-page.pdf"
        with pdf.open() as raw:
            page = raw.new_page(width=595, height=842)
            page.insert_text((300, 421), "Rotated content")
            page.set_rotation(90)
            raw.save(source)
        doc = PdfDocument(source)
        self.assertEqual(doc.page_rotation(0), 90)
        self.assertAlmostEqual(doc.page_size(0)[0], 842, delta=.1)
        self.assertAlmostEqual(doc.page_size(0)[1], 595, delta=.1)

        doc.set_page_size([0], 595, 842, alignment="center")
        self.assertAlmostEqual(doc.page_size(0)[0], 595, delta=.1)
        self.assertAlmostEqual(doc.page_size(0)[1], 842, delta=.1)
        self.assertEqual(doc.page_rotation(0), 90)
        self.assertIn("Rotated content", doc._document[0].get_text())
        output = self.root / "resized-rotated.pdf"
        doc.save(output)
        with pdf.open(output) as reopened:
            self.assertAlmostEqual(reopened[0].rect.width, 595, delta=.1)
            self.assertAlmostEqual(reopened[0].rect.height, 842, delta=.1)
            self.assertEqual(reopened[0].rotation, 90)
            self.assertIn("Rotated content", reopened[0].get_text())
        doc.undo()
        self.assertAlmostEqual(doc.page_size(0)[0], 842, delta=.1)
        self.assertAlmostEqual(doc.page_size(0)[1], 595, delta=.1)
        doc.redo()
        self.assertAlmostEqual(doc.page_size(0)[0], 595, delta=.1)
        self.assertAlmostEqual(doc.page_size(0)[1], 842, delta=.1)
        doc.close()

    def test_page_size_applies_consistent_visible_dimensions_across_rotations(self):
        source = self.root / "mixed-rotation.pdf"
        with pdf.open() as raw:
            raw.new_page(width=595, height=842)
            rotated = raw.new_page(width=595, height=842)
            rotated.set_rotation(90)
            raw.new_page(width=595, height=842)
            raw[2].set_rotation(270)
            raw.save(source)
        doc = PdfDocument(source)
        doc.set_page_size([0, 1, 2], 600, 800)
        for number in range(3):
            self.assertAlmostEqual(doc.page_size(number)[0], 600, delta=.1)
            self.assertAlmostEqual(doc.page_size(number)[1], 800, delta=.1)
        self.assertEqual([doc.page_rotation(number) for number in range(3)], [0, 90, 270])
        doc.close()

    def test_invalid_page_replacement_does_not_create_an_undo_record(self):
        incoming = self.root / "replacement-source.pdf"
        with pdf.open() as raw:
            raw.new_page()
            raw.save(incoming)
        doc = PdfDocument(self.source)
        with self.assertRaisesRegex(ValueError, "来源页码超出范围"):
            doc.replace_pages([0], incoming, source_numbers=[5])
        self.assertEqual(doc.page_count, 1)
        self.assertIn("Replace this title", doc._document[0].get_text())
        self.assertFalse(doc.dirty)
        self.assertFalse(doc.can_undo)
        doc.close()

    def test_replace_pages_preserves_page_links_bookmarks_and_imported_objects(self):
        target = self.root / "replacement-target.pdf"
        incoming = self.root / "replacement-source.pdf"
        with pdf.open() as raw:
            for label in ("keep before", "old middle", "old ending"):
                page = raw.new_page(width=500, height=700)
                page.insert_text((60, 85), label, fontsize=18)
            raw[0].insert_link({
                "kind": pdf.LINK_GOTO,
                "from": pdf.Rect(50, 110, 220, 135),
                "page": 1,
                "to": pdf.Point(70, 90),
            })
            raw.set_toc([[1, "Opening", 1], [1, "Middle marker", 2],
                         [1, "Ending marker", 3]])
            raw.save(target)
        with pdf.open() as raw:
            first = raw.new_page(width=500, height=700)
            first.insert_text((60, 85), "incoming form page", fontsize=18)
            first.add_text_annot((65, 125), "incoming note")
            widget = pdf.Widget()
            widget.field_name = "incoming_field"
            widget.field_type = pdf.PDF_WIDGET_TYPE_TEXT
            widget.field_value = "imported value"
            widget.rect = pdf.Rect(60, 170, 250, 198)
            first.add_widget(widget)
            second = raw.new_page(width=595, height=842)
            second.insert_text((70, 105), "incoming rotated page", fontsize=18)
            second.set_rotation(90)
            second.insert_link({
                "kind": pdf.LINK_GOTO,
                "from": pdf.Rect(60, 140, 230, 165),
                "page": 0,
                "to": pdf.Point(75, 90),
            })
            raw.save(incoming)

        doc = PdfDocument(target)
        doc.replace_pages([1, 2], incoming, source_numbers=[0, 1])
        self.assertEqual(doc.page_count, 3)
        self.assertIn("keep before", doc._document[0].get_text())
        self.assertIn("incoming form page", doc._document[1].get_text())
        self.assertIn("incoming rotated page", doc._document[2].get_text())
        self.assertEqual(doc.page_rotation(2), 90)
        self.assertEqual(doc._document[0].get_links()[0]["page"], 1)
        self.assertEqual(doc._document[2].get_links()[0]["page"], 1)
        self.assertEqual(doc._document.get_toc(simple=True), [
            [1, "Opening", 1], [1, "Middle marker", 2], [1, "Ending marker", 3],
        ])
        self.assertEqual(list(doc._document[1].annots())[0].info["content"], "incoming note")
        widgets = list(doc._document[1].widgets())
        self.assertEqual(len(widgets), 1)
        self.assertEqual(widgets[0].field_name, "incoming_field")
        self.assertEqual(widgets[0].field_value, "imported value")

        output = self.root / "replaced.pdf"
        doc.save(output)
        with pdf.open(output) as reopened:
            self.assertEqual(reopened.page_count, 3)
            self.assertIn("incoming form page", reopened[1].get_text())
            self.assertEqual(reopened[0].get_links()[0]["page"], 1)
            self.assertEqual(reopened[2].get_links()[0]["page"], 1)
            self.assertEqual(list(reopened[1].annots())[0].info["content"], "incoming note")
            self.assertEqual(list(reopened[1].widgets())[0].field_value, "imported value")
            self.assertEqual(reopened.get_toc(), [
                [1, "Opening", 1], [1, "Middle marker", 2], [1, "Ending marker", 3],
            ])
        doc.undo()
        self.assertIn("old middle", doc._document[1].get_text())
        self.assertIn("old ending", doc._document[2].get_text())
        self.assertEqual(doc._document[0].get_links()[0]["page"], 1)
        doc.redo()
        self.assertIn("incoming form page", doc._document[1].get_text())
        self.assertEqual(doc._document[2].get_links()[0]["page"], 1)
        doc.close()

    def test_selecting_region_returns_copyable_pdf_text(self):
        doc = PdfDocument(self.source)
        hits = doc.search("Keep this text")[0][1]
        rect = hits[0] + (-2, -2, 2, 2)
        self.assertIn("Keep this text", doc.text_in_rect(0, rect))
        doc.close()

    def test_batch_edit_is_one_undoable_change(self):
        doc = PdfDocument(self.source)
        old = doc.page_count
        with doc.batch_edit():
            doc.insert_blank(1)
            doc.insert_blank(2)
        self.assertEqual(doc.page_count, old + 2)
        doc.undo()
        self.assertEqual(doc.page_count, old)
        self.assertFalse(doc.can_undo)
        doc.close()

    def test_protecting_document_clears_pre_encryption_undo_history(self):
        doc = PdfDocument(self.source)
        doc.set_metadata(title="Before protection")
        output = self.root / "protected.pdf"
        doc.save_protected(output, "correct horse battery")
        self.assertFalse(doc.can_undo)
        self.assertFalse(doc.can_redo)
        with pdf.open(output) as encrypted:
            self.assertTrue(encrypted.is_encrypted)
            self.assertTrue(encrypted.authenticate("correct horse battery"))
        doc.close()

    def test_remove_password_writes_verified_unencrypted_copy(self):
        encrypted_path = self.root / "encrypted.pdf"
        with pdf.open(self.source) as raw:
            raw.save(encrypted_path, encryption=pdf.PDF_ENCRYPT_AES_256,
                     user_pw="original-password", owner_pw="owner-password")
        original_bytes = encrypted_path.read_bytes()
        document = PdfDocument(encrypted_path)
        self.assertTrue(document.authenticate("original-password"))
        output = self.root / "decrypted.pdf"
        result = document.save_without_password(output, "original-password")
        self.assertEqual(result, output.resolve())
        self.assertEqual(encrypted_path.read_bytes(), original_bytes)
        self.assertTrue(document.is_encrypted)
        with pdf.open(output) as plain:
            self.assertFalse(plain.is_encrypted)
            self.assertEqual(plain.page_count, document.page_count)
            self.assertIn("Keep this text", plain[0].get_text())
        document.close()

    def test_remove_password_rejects_wrong_password_without_output(self):
        encrypted_path = self.root / "encrypted.pdf"
        with pdf.open(self.source) as raw:
            raw.save(encrypted_path, encryption=pdf.PDF_ENCRYPT_AES_256,
                     user_pw="original-password", owner_pw="owner-password")
        document = PdfDocument(encrypted_path)
        self.assertTrue(document.authenticate("original-password"))
        output = self.root / "must-not-exist.pdf"
        with self.assertRaisesRegex(ValueError, "原密码不正确"):
            document.save_without_password(output, "incorrect-password")
        self.assertFalse(output.exists())
        with self.assertRaisesRegex(ValueError, "覆盖原件"):
            document.save_without_password(encrypted_path, "original-password")
        self.assertTrue(encrypted_path.exists())
        document.close()


if __name__ == "__main__":
    unittest.main()
