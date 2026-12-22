"""Document and UI outcomes for paper resizing and proportional fitting."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pikepdf
import pymupdf as pdf
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from pdf_studio.core.document import PdfDocument
from pdf_studio.ui.main_window import MainWindow
from pdf_studio.ui.page_operations import PageSizeDialog


class PageResizeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def assertRect(self, actual, expected, delta=.05):
        for a, b in zip(actual, expected):
            self.assertAlmostEqual(a, b, delta=delta)

    def make_source(self, rotation=0, cropped=False):
        path = self.root / f'source-{rotation}-{cropped}.pdf'
        with pdf.open() as raw:
            page = raw.new_page(width=600, height=800)
            page.insert_text((120, 180), 'Visible title', fontsize=20)
            page.draw_rect((130, 250, 250, 300), fill=(.2, .5, .8))
            pix = pdf.Pixmap(pdf.csRGB, (0, 0, 20, 20), False)
            pix.clear_with(0x66)
            page.insert_image((140, 320, 220, 400), pixmap=pix)
            page.add_highlight_annot(page.search_for('Visible title'))
            note = page.add_text_annot((150, 450), 'Parent note')
            page.add_text_annot((190, 450), 'Reply').set_irt_xref(note.xref)
            widgets = []
            for name, value, rect in (
                    ('customer', 'Alice', pdf.Rect(260, 330, 400, 370)),
                    ('accept', 'Yes', pdf.Rect(270, 290, 290, 310))):
                widget = pdf.Widget()
                widget.field_name = name
                widget.field_type = (pdf.PDF_WIDGET_TYPE_CHECKBOX if name == 'accept'
                                     else pdf.PDF_WIDGET_TYPE_TEXT)
                widget.field_value = value
                widget.text_fontsize = 18
                widget.rect = rect
                widgets.append(page.add_widget(widget).xref)
            raw.xref_set_key(raw.pdf_catalog(), 'AcroForm/Fields',
                             '[' + ' '.join(f'{xref} 0 R' for xref in widgets) + ']')
            page.insert_link({'kind': pdf.LINK_URI, 'from': pdf.Rect(130, 500, 260, 530),
                              'uri': 'https://example.org/resize'})
            if cropped:
                page.set_cropbox(pdf.Rect(80, 100, 530, 700))
            page.set_rotation(rotation)
            raw.new_page(width=500, height=700)
            raw[1].insert_link({'kind': pdf.LINK_GOTO, 'from': pdf.Rect(10, 10, 80, 40),
                                'page': 0, 'to': pdf.Point(140, 180)})
            raw.set_toc([[1, 'Title', 1, {'kind': pdf.LINK_GOTO, 'page': 0,
                                        'to': pdf.Point(140, 180)}]])
            raw.save(path)
        return path

    def test_fit_preserves_rotated_cropped_objects_undo_and_reopen(self):
        for rotation in (0, 90, 180, 270):
            with self.subTest(rotation=rotation):
                path = self.make_source(rotation, cropped=True)
                source_bytes = path.read_bytes()
                document = PdfDocument(path)
                page = document._page(0)
                width, height = page.rect.width, page.rect.height
                factor = min(320 / width, 400 / height)
                dx, dy = (320 - width * factor) / 2, (400 - height * factor) / 2
                transform = pdf.Matrix(factor, 0, 0, factor, dx, dy)
                old_word = page.search_for('Visible title')[0] * page.rotation_matrix
                old_widget = next(page.widgets()).rect * page.rotation_matrix
                old_uri = page.get_links()[0]['from']
                old_annotation = next(page.annots()).rect * page.rotation_matrix
                images = len(page.get_images())
                old_pixels = page.get_pixmap().samples
                untouched = document._page(1).get_pixmap().samples
                document.set_page_size([0], 320, 400, content_mode='fit')
                page = document._page(0)
                self.assertEqual(document.page_size(0), (320, 400))
                self.assertEqual(page.rotation, rotation)
                self.assertRect(page.search_for('Visible title')[0] * page.rotation_matrix,
                                old_word * transform)
                self.assertRect(next(page.widgets()).rect * page.rotation_matrix,
                                old_widget * transform)
                self.assertRect(page.get_links()[0]['from'], old_uri * transform)
                self.assertRect(next(page.annots()).rect * page.rotation_matrix,
                                old_annotation * transform)
                self.assertEqual(next(page.widgets()).field_value, 'Alice')
                self.assertEqual(len(page.get_images()), images)
                self.assertEqual(document._page(1).get_pixmap().samples, untouched)
                self.assertEqual(len(document._undo), 1)
                resized_pixels = page.get_pixmap().samples
                output = self.root / f'fitted-{rotation}.pdf'
                document.save(output)
                self.assertEqual(path.read_bytes(), source_bytes)
                reopened = PdfDocument(output)
                self.assertEqual(reopened._page(0).get_pixmap().samples, resized_pixels)
                self.assertEqual(next(reopened._page(0).widgets()).field_value, 'Alice')
                self.assertEqual(reopened._page(1).get_links()[0]['page'], 0)
                self.assertEqual(reopened._document.get_toc()[0][2], 1)
                reopened.close()
                document.undo()
                self.assertEqual(document._page(0).get_pixmap().samples, old_pixels)
                document.redo()
                self.assertEqual(document._page(0).get_pixmap().samples, resized_pixels)
                document.close()

    def test_managed_text_can_be_edited_after_two_fits_without_double_scaling(self):
        path = self.make_source()
        document = PdfDocument(path)
        identifier = document.add_styled_text(
            0, pdf.Rect(110, 570, 500, 650), 'Managed title', fontsize=20,
            family='Arial')
        document.set_page_size([0], 300, 400, content_mode='fit')
        document.set_page_size([0], 600, 800, content_mode='fit')
        details = document.editable_page_texts(0)[0]
        self.assertRect(details['rect'], (110, 570, 500, 650))
        self.assertAlmostEqual(details['fontsize'], 20)
        document.add_styled_text(0, pdf.Rect(120, 560, 500, 650), 'Updated title',
                                 fontsize=20, family='Arial', replace_id=identifier)
        page = document._page(0)
        self.assertNotIn('Managed title', page.get_text())
        rect = page.search_for('Updated title')[0]
        self.assertGreater(rect.x0, 120)
        self.assertLess(rect.x0, 140)
        self.assertGreater(rect.y0, 560)
        self.assertLess(rect.y1, 610)
        self.assertIn('Visible title', page.get_text())
        document.save(self.root / 'managed-fitted.pdf')
        document.close()

    def test_removing_or_replacing_managed_text_keeps_page_transform(self):
        path = self.make_source()
        document = PdfDocument(path)
        identifier = document.add_styled_text(
            0, pdf.Rect(110, 570, 500, 650), 'Managed title', fontsize=20,
            family='Arial')
        original = document._page(0).search_for('Visible title')[0]
        document.set_page_size([0], 300, 400, content_mode='fit')
        expected = document._page(0).search_for('Visible title')[0]
        self.assertNotEqual(tuple(original), tuple(expected))
        document.remove_page_text(0, identifier)
        self.assertEqual(document._page(0).search_for('Visible title')[0], expected)
        self.assertNotIn('Managed title', document._page(0).get_text())
        document.undo()
        self.assertIn('Managed title', document._page(0).get_text())
        document.add_styled_text(0, pdf.Rect(40, 290, 230, 330), 'Updated title',
                                 fontsize=11, family='Arial', replace_id=identifier)
        self.assertEqual(document._page(0).search_for('Visible title')[0], expected)
        self.assertIn('Updated title', document._page(0).get_text())
        updated = document._page(0).search_for('Updated title')[0]
        self.assertGreater(updated.x0, 40)
        self.assertLess(updated.x0, 50)
        self.assertGreater(updated.y0, 290)
        self.assertLess(updated.y0, 310)
        document.close()

    def test_managed_text_only_page_supports_fit_edit_move_and_removal(self):
        path = self.root / 'only-managed.pdf'
        with pdf.open() as raw:
            raw.new_page(width=600, height=800)
            raw.save(path)
        document = PdfDocument(path)
        identifier = document.add_styled_text(
            0, pdf.Rect(110, 570, 500, 650), 'Managed title', fontsize=24,
            family='Arial')
        document.set_page_size([0], 400, 400, content_mode='fit')
        document.move_page_text(0, identifier, pdf.Rect(300, 60, 395, 130))
        result = document._page(0).search_for('Managed title')[0]
        self.assertGreater(result.x0, 300)
        self.assertLess(result.x0, 310)
        document.remove_page_text(0, identifier)
        self.assertEqual(document._page(0).get_text().strip(), '')
        document.close()

    def test_crop_mode_updates_managed_text_coordinates_and_keeps_size(self):
        path = self.make_source()
        document = PdfDocument(path)
        document.add_styled_text(0, (120, 570, 500, 650), 'Managed title',
                                 fontsize=20, family='Arial')
        document.set_page_size([0], 800, 1000)
        record = document.editable_page_texts(0)[0]
        self.assertRect(record['rect'], (220, 670, 600, 750))
        self.assertEqual(record['fontsize'], 20)
        self.assertGreater(document._page(0).search_for('Managed title')[0].x0, 220)
        document.close()

    def test_fit_keeps_original_crop_clipping_and_pdf_lower_left_alignment(self):
        path = self.root / 'clipped.pdf'
        with pdf.open() as raw:
            page = raw.new_page(width=600, height=800)
            page.draw_rect((0, 0, 600, 80), color=None, fill=(1, 0, 0))
            page.draw_rect((120, 150, 200, 210), color=None, fill=(0, 0, 1))
            page.set_cropbox(pdf.Rect(100, 100, 500, 700))
            raw.save(path)
        document = PdfDocument(path)
        document.set_page_size([0], 400, 400, alignment='lower_left', content_mode='fit')
        page = document._page(0)
        blue = next(item for item in page.get_drawings() if item.get('fill') == (0, 0, 1))
        self.assertRect(blue['rect'], (13.3333, 33.3333, 66.6667, 73.3333))
        pix = page.get_pixmap()
        self.assertEqual(pix.pixel(390, 10), (255, 255, 255))
        self.assertEqual(pix.pixel(10, 1), (255, 255, 255))
        self.assertEqual(pix.pixel(30, 50), (0, 0, 255))
        document.close()

    def test_cancel_and_failure_leave_history_and_source_unchanged(self):
        path = self.make_source()
        document = PdfDocument(path)
        document.rotate_page(1)
        revision, undo_count = document._revision, len(document._undo)
        pixels = [page.get_pixmap().samples for page in document._document]
        source = path.read_bytes()
        calls = []

        def cancel(value, total):
            calls.append((value, total))
            return False

        with self.assertRaises(InterruptedError):
            document.set_page_size([0, 1], 300, 400, content_mode='fit',
                                    progress_callback=cancel)
        self.assertEqual(calls, [(1, 2)])
        for kwargs in ({'content_mode': 'invalid'}, {'alignment': 'invalid'},
                       {'width': float('nan')}):
            with self.assertRaises(ValueError):
                values = dict(width=300, height=400, content_mode='fit')
                values.update(kwargs)
                document.set_page_size([0, 1], **values)
        self.assertEqual(document._revision, revision)
        self.assertEqual(len(document._undo), undo_count)
        self.assertEqual([page.get_pixmap().samples for page in document._document], pixels)
        self.assertEqual(path.read_bytes(), source)
        document.close()

    def test_fit_preserves_encryption_password_and_restricted_permissions(self):
        path = self.root / 'encrypted.pdf'
        with pdf.open() as raw:
            page = raw.new_page(width=600, height=800)
            page.insert_text((100, 100), 'Encrypted title')
            raw.save(path, encryption=pdf.PDF_ENCRYPT_AES_256, owner_pw='owner',
                      user_pw='reader', permissions=pdf.PDF_PERM_MODIFY | pdf.PDF_PERM_PRINT)
        document = PdfDocument(path)
        self.assertTrue(document.authenticate('owner'))
        permission = document._document.permissions
        document.set_page_size([0], 300, 400, content_mode='fit')
        self.assertEqual(document._document.permissions, permission)
        output = self.root / 'encrypted-fitted.pdf'
        document.save(output)
        with pdf.open(output) as reopened:
            self.assertTrue(reopened.is_encrypted)
            self.assertTrue(reopened.authenticate('reader'))
            self.assertFalse(reopened.permissions & pdf.PDF_PERM_COPY)
            self.assertIn('Encrypted title', reopened[0].get_text())
        document.close()

    def test_malformed_acroform_is_rejected_without_saving_or_losing_edits(self):
        source = self.root / 'orphan-widget.pdf'
        with pdf.open() as raw:
            page = raw.new_page(width=600, height=800)
            widget = pdf.Widget()
            widget.field_name = 'orphan'
            widget.field_type = pdf.PDF_WIDGET_TYPE_TEXT
            widget.rect = pdf.Rect(100, 100, 200, 130)
            page.add_widget(widget)
            raw.save(source)
        with pikepdf.open(source) as raw:
            raw.Root.AcroForm.Fields = pikepdf.Array()
            damaged = BytesIO()
            raw.save(damaged, encryption=False)
        source.write_bytes(damaged.getvalue())
        document = PdfDocument(source)
        document.add_styled_text(0, pdf.Rect(100, 500, 300, 550), 'Pending edit')
        revision = document._revision
        pixels = document._page(0).get_pixmap().samples
        with self.assertRaisesRegex(ValueError, '表单字段与页面控件未正确关联'):
            document.set_page_size([0], 300, 400, content_mode='fit')
        self.assertEqual(document._revision, revision)
        self.assertEqual(len(document._undo), 1)
        self.assertEqual(document._page(0).get_pixmap().samples, pixels)
        self.assertEqual(len(list(document._page(0).widgets())), 1)
        document.close()
        with pdf.open(source) as reopened_source:
            self.assertEqual(reopened_source.page_count, 1)
            self.assertEqual(len(list(reopened_source[0].widgets())), 1)

    def test_malformed_acroform_still_allows_crop_only_page_resize(self):
        source = self.root / 'orphan-widget-crop.pdf'
        with pdf.open() as raw:
            page = raw.new_page(width=600, height=800)
            widget = pdf.Widget()
            widget.field_name = 'orphan'
            widget.field_type = pdf.PDF_WIDGET_TYPE_TEXT
            widget.field_value = 'Keep me'
            widget.rect = pdf.Rect(100, 600, 200, 630)
            page.add_widget(widget)
            raw.save(source)
        with pikepdf.open(source) as raw:
            raw.Root.AcroForm.Fields = pikepdf.Array()
            damaged = BytesIO()
            raw.save(damaged, encryption=False)
        source.write_bytes(damaged.getvalue())
        with pikepdf.open(source) as raw:
            original_pdf_rect = next(
                list(annot.Rect) for annot in raw.pages[0].Annots
                if str(annot.get('/Subtype', '')) == '/Widget')

        document = PdfDocument(source)
        before = document._page(0).get_pixmap().samples
        widget_before = next(document._page(0).widgets())
        rect_before, value_before = widget_before.rect, widget_before.field_value
        document.set_page_size([0], 300, 400, alignment='lower_left', content_mode='crop')
        self.assertEqual(document.page_size(0), (300, 400))
        widget_after = next(document._page(0).widgets())
        self.assertEqual(widget_after.field_value, value_before)
        self.assertEqual(widget_after.rect, pdf.Rect(
            rect_before.x0, rect_before.y0 - 400, rect_before.x1, rect_before.y1 - 400))
        self.assertEqual(len(document._undo), 1)

        output = self.root / 'orphan-widget-crop-saved.pdf'
        document.save(output)
        reopened = PdfDocument(output)
        self.assertEqual(reopened.page_size(0), (300, 400))
        reopened_widget = next(reopened._page(0).widgets())
        self.assertEqual(reopened_widget.field_value, value_before)
        self.assertEqual(reopened_widget.rect, widget_after.rect)
        reopened.close()
        with pikepdf.open(output) as raw:
            output_pdf_rect = next(
                list(annot.Rect) for annot in raw.pages[0].Annots
                if str(annot.get('/Subtype', '')) == '/Widget')
            self.assertEqual(output_pdf_rect, original_pdf_rect)
        document.undo()
        self.assertEqual(document.page_size(0), (600, 800))
        self.assertEqual(document._page(0).get_pixmap().samples, before)
        document.close()

    def test_dialog_preview_cancel_and_window_fit_are_consistent(self):
        path = self.make_source()
        document = PdfDocument(path)
        dialog = PageSizeDialog(document, 0)
        dialog.paper.setCurrentText('自定义')
        dialog.width_mm.setValue(110)
        dialog.height_mm.setValue(150)
        dialog.content_mode.setCurrentIndex(1)
        dialog.all_pages.setChecked(False)
        dialog.page_range.setText('1')
        QTest.qWait(150)
        self.assertIn('按同一比例适配', dialog.summary.text())
        self.assertFalse(dialog.after_preview.pixmap().isNull())
        spec = dialog.specification()
        dialog.reject()
        self.assertFalse(document.dirty)
        self.assertFalse(document.can_undo)
        document.close()
        dialog.deleteLater()
        window = MainWindow()
        window.document = PdfDocument(path)
        with patch.object(PageSizeDialog, 'exec', return_value=QDialog.DialogCode.Accepted), \
             patch.object(PageSizeDialog, 'specification', return_value=spec), \
             patch.object(QMessageBox, 'warning') as warning:
            window.change_page_size()
        warning.assert_not_called()
        self.assertAlmostEqual(window.document.page_size(0)[0], spec['width'], places=3)
        self.assertLess(window.document._page(0).search_for('Visible title')[0].width, 120)
        self.assertEqual(len(window.document._undo), 1)
        window.undo()
        self.assertEqual(window.document.page_size(0), (600, 800))
        window.document.close()
        window.document = None
        window._recovery_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_fit_updates_named_destinations_actions_and_zoom_once(self):
        source = self.make_source()
        path = self.root / 'destinations.pdf'
        with pikepdf.open(source) as raw:
            target = raw.pages[0].obj
            xyz = raw.make_indirect(pikepdf.Array([target, pikepdf.Name('/XYZ'), 100, 700, 2]))
            raw.Root.OpenAction = xyz
            raw.Root.Names = pikepdf.Dictionary(Dests=pikepdf.Dictionary(Names=pikepdf.Array([
                pikepdf.String('xyz'), xyz,
                pikepdf.String('rectangle'), pikepdf.Array([target, pikepdf.Name('/FitR'), 100, 200, 500, 700]),
                pikepdf.String('horizontal'), pikepdf.Array([target, pikepdf.Name('/FitH'), 700]),
                pikepdf.String('vertical'), pikepdf.Array([target, pikepdf.Name('/FitV'), 100]),
            ])))
            raw.save(path)
        document = PdfDocument(path)
        document.set_page_size([0], 300, 500, content_mode='fit')
        output = self.root / 'destinations-fitted.pdf'
        document.save(output)
        with pikepdf.open(output) as raw:
            names = raw.Root.Names.Dests.Names
            self.assertEqual(list(raw.Root.OpenAction)[2:], [50, 400, 4])
            self.assertEqual(list(names[1])[2:], [50, 400, 4])
            self.assertEqual(list(names[3])[2:], [50, 150, 250, 400])
            self.assertEqual(list(names[5])[2:], [400])
            self.assertEqual(list(names[7])[2:], [50])
        document.undo()
        with pikepdf.open(BytesIO(document._snapshot())) as raw:
            self.assertEqual(list(raw.Root.OpenAction)[2:], [100, 700, 2])
        document.close()

    def test_unsupported_fit_is_rejected_without_losing_pending_edits(self):
        for scenario in ('outside-crop', 'xfa', 'media', 'unbalanced', 'user-unit'):
            with self.subTest(scenario=scenario):
                source = self.make_source()
                path = self.root / f'{scenario}.pdf'
                with pikepdf.open(source) as raw:
                    page = raw.pages[0]
                    if scenario == 'outside-crop':
                        page.CropBox = pikepdf.Array([200, 200, 500, 700])
                    elif scenario == 'xfa':
                        raw.Root.AcroForm.XFA = raw.make_stream(b'<xdp/>')
                    elif scenario == 'media':
                        page.Annots.append(raw.make_indirect(pikepdf.Dictionary(
                            Type=pikepdf.Name('/Annot'), Subtype=pikepdf.Name('/RichMedia'),
                            Rect=pikepdf.Array([10, 10, 20, 20]))))
                    elif scenario == 'user-unit':
                        page.obj.UserUnit = 2
                    else:
                        page.Contents = raw.make_stream(b'q\n')
                    raw.save(path)
                document = PdfDocument(path)
                document.rotate_page(1)
                before = document._page(0).get_pixmap().samples
                revision = document._revision
                with self.assertRaises(ValueError):
                    document.set_page_size([0], 300, 400, content_mode='fit')
                self.assertEqual(document._revision, revision)
                self.assertEqual(len(document._undo), 1)
                self.assertEqual(document._page(0).get_pixmap().samples, before)
                document.close()

    def test_fit_handles_nonzero_media_origin_and_shared_content(self):
        path = self.root / 'offset.pdf'
        with pdf.open() as raw:
            page = raw.new_page(width=600, height=800)
            page.set_mediabox(pdf.Rect(30, 40, 630, 840))
            page.insert_text((130, 200), 'Scaled units', fontsize=20)
            page.set_cropbox(pdf.Rect(80, 100, 530, 700))
            page.set_rotation(270)
            raw.fullcopy_page(0)
            raw.save(path)
        document = PdfDocument(path)
        page = document._page(0)
        original = page.search_for('Scaled units')[0] * page.rotation_matrix
        width, height = page.rect.width, page.rect.height
        scale = min(320 / width, 400 / height)
        transform = pdf.Matrix(scale, 0, 0, scale,
                               (320 - scale * width) / 2, (400 - scale * height) / 2)
        second_page = document._page(1).get_pixmap().samples
        document.set_page_size([0], 320, 400, content_mode='fit')
        page = document._page(0)
        self.assertRect(page.search_for('Scaled units')[0] * page.rotation_matrix,
                        original * transform)
        self.assertEqual(document.page_size(0), (320, 400))
        self.assertEqual(document._page(1).get_pixmap().samples, second_page)
        document.close()


if __name__ == '__main__':
    unittest.main()
