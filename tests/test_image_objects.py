"""Direct editing of image instances in a PDF content stream."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import sys

import pymupdf as pdf
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from pdf_studio.core.document import PdfDocument
from pdf_studio.ui.canvas import PageCanvas
from pdf_studio.ui.main_window import ImageObjectDialog, MainWindow


class ImageObjectsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def _image(self, name, size=(40, 20), color=0xD02020):
        pixmap = pdf.Pixmap(pdf.csRGB, (0, 0, *size), False)
        rgb = tuple((color >> shift) & 255 for shift in (16, 8, 0))
        for y in range(size[1]):
            for x in range(size[0]):
                pixmap.set_pixel(x, y, rgb)
        path = self.root / name
        pixmap.save(path)
        return path

    def _source(self, path, placements, text=None):
        image = self._image("source.png")
        with pdf.open() as doc:
            page = doc.new_page(width=500, height=700)
            if text:
                page.insert_text((110, 250), text, fontsize=14)
            for rect, rotation in placements:
                page.insert_image(rect, filename=str(image), rotate=rotation)
            doc.save(path)

    def test_replaced_image_resource_is_not_listed_after_save_and_reopen(self):
        source = self.root / "source.pdf"
        self._source(source, [((70, 200, 170, 250), 0)])
        doc = PdfDocument(source)
        original = doc.image_objects(0)[0]
        replacement = self._image("replacement.png", (20, 40), 0x2070D0)

        doc.replace_image(0, original["xref"], original["rect"], replacement)
        objects = doc.image_objects(0)
        self.assertEqual(len(objects), 1)
        self.assertNotEqual(objects[0]["xref"], original["xref"])
        # PyMuPDF's resource list can contain an unused old XObject; it must not
        # be mistaken for a visible/selectable image instance.
        self.assertIn(original["xref"], [item[0] for item in doc._document[0].get_images(full=True)])

        moved = objects[0]["rect"] + (35, 45, 35, 45)
        doc.move_image(0, objects[0]["xref"], objects[0]["rect"], moved)
        saved = self.root / "saved.pdf"
        doc.save(saved)
        doc.close()

        reopened = PdfDocument(saved)
        after = reopened.image_objects(0)
        self.assertEqual(len(after), 1)
        self.assertAlmostEqual(after[0]["rect"].x0, moved.x0, delta=.5)
        self.assertAlmostEqual(after[0]["rect"].y0, moved.y0, delta=.5)
        reopened.close()

    def test_same_xref_placements_can_be_edited_individually(self):
        source = self.root / "repeated.pdf"
        first = pdf.Rect(60, 180, 140, 220)
        second = pdf.Rect(250, 320, 330, 360)
        self._source(source, [(first, 0), (second, 0)])
        doc = PdfDocument(source)
        objects = doc.image_objects(0)
        self.assertEqual(len(objects), 2)
        self.assertEqual(objects[0]["xref"], objects[1]["xref"])

        moved = first + (30, 25, 30, 25)
        doc.move_image(0, objects[0]["xref"], objects[0]["rect"], moved)
        objects = doc.image_objects(0)
        self.assertEqual(len(objects), 2)
        self.assertTrue(any(abs(item["rect"].x0 - moved.x0) < .5 for item in objects))
        self.assertTrue(any(abs(item["rect"].x0 - second.x0) < .5 for item in objects))

        moved_object = next(item for item in objects if abs(item["rect"].x0 - moved.x0) < .5)
        doc.delete_image(0, moved_object["xref"], moved_object["rect"])
        remaining = doc.image_objects(0)
        self.assertEqual(len(remaining), 1)
        self.assertAlmostEqual(remaining[0]["rect"].x0, second.x0, delta=.5)
        doc.close()

    def test_image_edit_removes_only_image_and_preserves_overlapping_text(self):
        source = self.root / "overlap.pdf"
        self._source(source, [((80, 190, 190, 245), 0)], text="Keep over image")
        doc = PdfDocument(source)
        image = doc.image_objects(0)[0]
        doc.delete_image(0, image["xref"], image["rect"])
        page = doc._document[0]
        self.assertIn("Keep over image", page.get_text())
        self.assertEqual(doc.image_objects(0), [])
        doc.undo()
        self.assertIn("Keep over image", doc._document[0].get_text())
        self.assertEqual(len(doc.image_objects(0)), 1)
        doc.close()

    def test_deleting_overlapping_image_keeps_the_other_image_visible(self):
        source = self.root / "overlapping-images.pdf"
        blue = self._image("blue.png", (30, 30), 0x2040D0)
        red = self._image("red.png", (30, 30), 0xD02020)
        overlap = pdf.Rect(100, 200, 200, 300)
        with pdf.open() as doc:
            page = doc.new_page(width=500, height=700)
            page.insert_image(overlap, filename=str(blue))
            page.insert_image(overlap, filename=str(red))
            doc.save(source)

        doc = PdfDocument(source)
        objects = doc.image_objects(0)
        self.assertEqual(len(objects), 2)
        red_object = max(objects, key=lambda item: item["xref"])
        doc.delete_image(0, red_object["xref"], red_object["rect"])

        page = doc._document[0]
        remaining = doc.image_objects(0)
        self.assertEqual(len(remaining), 1)
        self.assertNotEqual(remaining[0]["xref"], red_object["xref"])
        pixmap = page.get_pixmap(clip=overlap, alpha=False)
        pixel = pixmap.samples[0:3]
        self.assertEqual(tuple(pixel), (0x20, 0x40, 0xD0))
        doc.close()

    def test_replacing_lower_image_preserves_upper_image_order(self):
        source = self.root / "stacked.pdf"
        blue = self._image("blue.png", (30, 30), 0x2040D0)
        red = self._image("red.png", (30, 30), 0xD02020)
        green = self._image("green.png", (30, 30), 0x20D040)
        overlap = pdf.Rect(100, 200, 200, 300)
        with pdf.open() as doc:
            page = doc.new_page(width=500, height=700)
            page.insert_image(overlap, filename=str(blue))
            page.insert_image(overlap, filename=str(red))
            doc.save(source)

        doc = PdfDocument(source)
        objects = doc.image_objects(0)
        self.assertEqual(len(objects), 2)
        lower = objects[0]
        doc.replace_image(0, lower["xref"], lower["rect"], green)
        self.assertEqual(len(doc.image_objects(0)), 2)
        pixmap = doc._document[0].get_pixmap(clip=overlap, alpha=False)
        center = ((pixmap.height // 2) * pixmap.width + pixmap.width // 2) * pixmap.n
        self.assertEqual(tuple(pixmap.samples[center:center + 3]), (0xD0, 0x20, 0x20))
        doc.close()

    def test_opacity_is_visible_and_survives_reopen_and_undo(self):
        source = self.root / "opacity.pdf"
        image_path = self._image("opacity.png", (20, 20), 0xD02020)
        rect = pdf.Rect(100, 200, 200, 300)
        with pdf.open() as doc:
            page = doc.new_page(width=500, height=700)
            page.insert_image(rect, filename=str(image_path))
            doc.save(source)

        doc = PdfDocument(source)
        image = doc.image_objects(0)[0]
        doc.move_image(0, image["xref"], image["rect"], image["rect"], opacity=.5)
        current = doc.image_objects(0)[0]
        self.assertAlmostEqual(current["opacity"], .5, delta=.001)
        pixmap = doc._document[0].get_pixmap(clip=current["rect"], alpha=False)
        center = ((pixmap.height // 2) * pixmap.width + pixmap.width // 2) * pixmap.n
        red_over_white = tuple(pixmap.samples[center:center + 3])
        self.assertTrue(200 < red_over_white[0] < 255)
        self.assertTrue(100 < red_over_white[1] < 180)
        doc.undo()
        self.assertAlmostEqual(doc.image_objects(0)[0]["opacity"], 1.0, delta=.001)
        doc.redo()
        self.assertAlmostEqual(doc.image_objects(0)[0]["opacity"], .5, delta=.001)
        saved = self.root / "opacity-saved.pdf"
        doc.save(saved)
        doc.close()

        reopened = PdfDocument(saved)
        self.assertAlmostEqual(reopened.image_objects(0)[0]["opacity"], .5, delta=.001)
        reopened.close()

    def test_crop_trims_source_pixels_and_round_trips_with_undo(self):
        source = self.root / "crop.pdf"
        path = self.root / "two-colors.png"
        pixmap = pdf.Pixmap(pdf.csRGB, (0, 0, 40, 20), False)
        for y in range(20):
            for x in range(40):
                pixmap.set_pixel(x, y, (0xD0, 0x20, 0x20) if x < 10 else (0x20, 0x40, 0xD0))
        pixmap.save(path)
        original_rect = pdf.Rect(100, 200, 200, 250)
        with pdf.open() as doc:
            page = doc.new_page(width=500, height=700)
            page.insert_image(original_rect, filename=str(path))
            doc.save(source)

        doc = PdfDocument(source)
        image = doc.image_objects(0)[0]
        with self.assertRaisesRegex(ValueError, "裁剪比例"):
            doc.move_image(0, image["xref"], image["rect"], image["rect"],
                           crop_margins=(49, 0, 50, 0))
        self.assertFalse(doc.can_undo)
        self.assertAlmostEqual(doc.image_objects(0)[0]["rect"].width, 100, delta=.5)
        doc.move_image(0, image["xref"], image["rect"], image["rect"],
                       crop_margins=(25, 0, 0, 0))
        cropped = doc.image_objects(0)[0]
        self.assertAlmostEqual(cropped["rect"].x0, 125, delta=.5)
        self.assertAlmostEqual(cropped["rect"].width, 75, delta=.5)
        pixmap = doc._document[0].get_pixmap(clip=cropped["rect"], alpha=False)
        self.assertEqual(tuple(pixmap.samples[:3]), (0x20, 0x40, 0xD0))

        doc.undo()
        restored = doc.image_objects(0)[0]
        self.assertAlmostEqual(restored["rect"].width, 100, delta=.5)
        doc.redo()
        saved = self.root / "crop-saved.pdf"
        doc.save(saved)
        doc.close()

        reopened = PdfDocument(saved)
        final = reopened.image_objects(0)[0]
        self.assertAlmostEqual(final["rect"].x0, 125, delta=.5)
        self.assertAlmostEqual(final["rect"].width, 75, delta=.5)
        reopened.close()

    def test_crop_margins_follow_source_orientation_after_rotation(self):
        source = self.root / "crop-rotated.pdf"
        path = self._image("crop-rotated.png", (40, 20), 0x2070D0)
        target = pdf.Rect(150, 200, 250, 250)
        with pdf.open() as doc:
            page = doc.new_page(width=500, height=700)
            page.insert_image(target, filename=str(path), rotate=90)
            doc.save(source)

        doc = PdfDocument(source)
        image = doc.image_objects(0)[0]
        self.assertEqual(image["rotation"], 90)
        doc.move_image(0, image["xref"], image["rect"], image["rect"],
                       rotation=90, crop_margins=(25, 0, 0, 0))
        cropped = doc.image_objects(0)[0]
        self.assertEqual(cropped["rotation"], 90)
        self.assertAlmostEqual(cropped["rect"].width, 25, delta=.5)
        self.assertAlmostEqual(cropped["rect"].height, 37.5, delta=.5)
        doc.close()

    def test_cropping_image_with_soft_mask_keeps_partial_transparency(self):
        source = self.root / "soft-mask.pdf"
        path = self.root / "soft-mask.png"
        pixmap = pdf.Pixmap(pdf.csRGB, (0, 0, 40, 20), False)
        for y in range(20):
            for x in range(40):
                pixmap.set_pixel(x, y, (0xD0, 0x20, 0x20))
        pixmap = pdf.Pixmap(pixmap, 1)
        alpha = bytes(0 if x < 10 else 128 for y in range(20) for x in range(40))
        pixmap.set_alpha(alpha, premultiply=False)
        pixmap.save(path)
        rect = pdf.Rect(100, 200, 200, 250)
        with pdf.open() as doc:
            page = doc.new_page(width=500, height=700)
            page.insert_image(rect, filename=str(path))
            doc.save(source)

        doc = PdfDocument(source)
        image = doc.image_objects(0)[0]
        extracted = doc._document.extract_image(image["xref"])
        self.assertTrue(extracted.get("smask"))
        doc.move_image(0, image["xref"], image["rect"], image["rect"],
                       crop_margins=(25, 0, 0, 0))
        cropped = doc.image_objects(0)[0]
        pixmap = doc._document[0].get_pixmap(clip=cropped["rect"], alpha=False)
        center = ((pixmap.height // 2) * pixmap.width + pixmap.width // 2) * pixmap.n
        pixel = tuple(pixmap.samples[center:center + 3])
        self.assertGreater(pixel[1], 80)
        self.assertLess(pixel[1], 180)
        doc.close()

    def test_rotation_round_trip_and_dialog_keep_aspect(self):
        source = self.root / "rotated.pdf"
        original_rect = pdf.Rect(100, 180, 200, 230)
        self._source(source, [(original_rect, 0)])
        doc = PdfDocument(source)
        image = doc.image_objects(0)[0]
        dialog = ImageObjectDialog(None, image["rect"], image["rotation"])
        dialog.fields["width"].setValue(160)
        self.assertAlmostEqual(dialog.fields["height"].value(), 80, delta=.1)
        dialog.opacity_field.setValue(65)
        dialog.crop_fields["left"].setValue(10)
        self.assertAlmostEqual(dialog.opacity_value(), .65, delta=.001)
        self.assertEqual(dialog.crop_margins(), (10, 0, 0, 0))
        dialog.rotation_field.setCurrentText("90°")
        rotated_rect = dialog.values()
        self.assertAlmostEqual(rotated_rect.width, 80, delta=.1)
        self.assertAlmostEqual(rotated_rect.height, 160, delta=.1)
        doc.move_image(0, image["xref"], image["rect"], rotated_rect,
                       dialog.rotation_value(), dialog.keep_aspect.isChecked())
        rotated = doc.image_objects(0)
        self.assertEqual(len(rotated), 1)
        self.assertEqual(rotated[0]["rotation"], 90)
        saved = self.root / "rotated-saved.pdf"
        doc.save(saved)
        doc.close()

        reopened = PdfDocument(saved)
        again = reopened.image_objects(0)
        self.assertEqual(len(again), 1)
        self.assertEqual(again[0]["rotation"], 90)
        self.assertAlmostEqual(again[0]["rect"].width, rotated_rect.width, delta=.5)
        self.assertAlmostEqual(again[0]["rect"].height, rotated_rect.height, delta=.5)
        reopened.close()

        unlocked = ImageObjectDialog(None, pdf.Rect(10, 20, 110, 70))
        unlocked.keep_aspect.setChecked(False)
        unlocked.fields["height"].setValue(20)
        self.assertAlmostEqual(unlocked.fields["width"].value(), 100, delta=.1)

    def test_canvas_corner_handle_resizes_and_locks_aspect_ratio(self):
        canvas = PageCanvas()
        canvas.set_page(QPixmap(300, 400), 1)
        canvas.set_mode("edit")
        canvas.set_image_selection({"rect": pdf.Rect(100, 100, 200, 150), "xref": 5})
        changes = []
        canvas.object_dragged.connect(lambda image, rect: changes.append((image, rect)))

        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=QPoint(224, 174))
        QTest.mouseMove(canvas, QPoint(274, 194), 20)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=QPoint(274, 194))

        self.assertEqual(len(changes), 1)
        self.assertAlmostEqual(changes[0][1].x0, 100, delta=.1)
        self.assertAlmostEqual(changes[0][1].y0, 100, delta=.1)
        self.assertAlmostEqual(changes[0][1].width, 150, delta=.1)
        self.assertAlmostEqual(changes[0][1].height, 75, delta=.1)

    def test_canvas_image_body_drag_moves_the_selected_object(self):
        canvas = PageCanvas()
        canvas.set_page(QPixmap(300, 400), 1)
        canvas.set_mode("edit")
        original = pdf.Rect(100, 100, 200, 150)
        canvas.set_image_selection({"rect": original, "xref": 5})
        changes = []
        canvas.object_dragged.connect(lambda image, rect: changes.append(rect))

        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=QPoint(174, 149))
        QTest.mouseMove(canvas, QPoint(194, 179), 20)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=QPoint(194, 179))

        self.assertEqual(len(changes), 1)
        self.assertAlmostEqual(changes[0].x0, 120, delta=.1)
        self.assertAlmostEqual(changes[0].y0, 130, delta=.1)
        self.assertAlmostEqual(changes[0].width, 100, delta=.1)
        self.assertAlmostEqual(changes[0].height, 50, delta=.1)

    def test_window_drag_and_resize_rotated_page_is_one_edit_and_reopens(self):
        for page_rotation in (0, 90):
            with self.subTest(page_rotation=page_rotation):
                source = self.root / f"window-drag-{page_rotation}.pdf"
                self._source(source, [((100, 200, 200, 250), 0)])
                with pdf.open(source) as doc:
                    doc[0].set_rotation(page_rotation)
                    doc.saveIncr()
                errors = []
                previous_hook = sys.excepthook
                sys.excepthook = lambda kind, error, traceback: errors.append(error)
                window = MainWindow()
                window.show()
                window.document = PdfDocument(source)
                try:
                    window._rebuild_thumbnails()
                    window.show_page(0)
                    QTest.qWait(60)
                    window.edit_content()
                    original = window.document.image_objects(0)[0]
                    displayed = window.document.display_rect(0, original["rect"])
                    canvas = window._canvas_by_page[0]
                    origin = canvas.page_origin()
                    center = QPoint(round(origin.x() + (displayed.x0 + displayed.x1) / 2 * canvas.scale),
                                    round(origin.y() + (displayed.y0 + displayed.y1) / 2 * canvas.scale))
                    QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=center)
                    self.assertIsNotNone(canvas.image_selection)
                    self.assertEqual(window.document._undo, [])

                    QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=center)
                    QTest.mouseMove(canvas, center + QPoint(24, 18), 15)
                    QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=center + QPoint(24, 18))
                    self.assertEqual(len(window.document._undo), 1)
                    moved = window.document.image_objects(0)[0]
                    moved_display = window.document.display_rect(0, moved["rect"])
                    self.assertAlmostEqual(moved_display.x0, displayed.x0 + 24 / window.zoom, delta=1)
                    self.assertAlmostEqual(moved_display.y0, displayed.y0 + 18 / window.zoom, delta=1)

                    canvas = window._canvas_by_page[0]
                    self.assertIsNotNone(canvas.image_selection)
                    origin = canvas.page_origin()
                    corner = QPoint(round(origin.x() + moved_display.x1 * canvas.scale),
                                    round(origin.y() + moved_display.y1 * canvas.scale))
                    QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=corner)
                    QTest.mouseMove(canvas, corner + QPoint(24, 18), 15)
                    QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=corner + QPoint(24, 18))
                    self.assertEqual(len(window.document._undo), 2)
                    resized = window.document.image_objects(0)[0]
                    self.assertGreater(resized["rect"].width, moved["rect"].width)
                    self.assertGreater(resized["rect"].height, moved["rect"].height)
                    saved = self.root / f"window-drag-{page_rotation}-saved.pdf"
                    window.document.save(saved)
                    with pdf.open(saved) as reopened:
                        final = pdf.Rect(reopened[0].get_image_info(xrefs=True)[0]["bbox"])
                        self.assertAlmostEqual(final.width, resized["rect"].width, delta=.5)
                    window.undo()
                    restored = window.document.image_objects(0)[0]
                    self.assertAlmostEqual(restored["rect"].width, moved["rect"].width, delta=.5)
                    # Reselect after undo, then activate the visible rotation
                    # control through the canvas rather than the core API.
                    restored_display = window.document.display_rect(0, restored["rect"])
                    canvas = window._canvas_by_page[0]
                    canvas.set_image_selection({**restored, "source_rect": restored["rect"],
                                                "rect": restored_display})
                    handle = canvas._image_rotation_handle(restored_display).toPoint()
                    QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=handle)
                    rotated = window.document.image_objects(0)[0]
                    self.assertEqual(rotated["rotation"], 90)
                    self.assertAlmostEqual(rotated["rect"].width, restored["rect"].height, delta=.5)
                    self.assertAlmostEqual(rotated["rect"].height, restored["rect"].width, delta=.5)
                finally:
                    window._resize_timer.stop()
                    window._continuous_render_timer.stop()
                    window._recovery_timer.stop()
                    window.document.close()
                    window.document = None
                    window.close()
                    window.deleteLater()
                    self.app.processEvents()
                    sys.excepthook = previous_hook
                self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
