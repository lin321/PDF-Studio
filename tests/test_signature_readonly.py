"""Signed documents remain intact and become read-only in the editor."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import logging
from unittest.mock import patch

import pymupdf as pdf
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from pdf_studio.core.document import PdfDocument
from pdf_studio.core.signatures import sign_pdf, verify_signatures
from pdf_studio.ui.digital_signature_dialog import DigitalSignatureDialog
from pdf_studio.ui.main_window import MainWindow


class SignedReadonlyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        source = self.root / "source.pdf"
        with pdf.open() as raw:
            page = raw.new_page(width=420, height=600)
            page.insert_text((50, 80), "Signed content", fontsize=16)
            raw.save(source)
        certificate = self.root / "local.p12"
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Local Test Signer")])
        now = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(minutes=1))
                .not_valid_after(now + timedelta(days=2))
                .sign(key, hashes.SHA256()))
        certificate.write_bytes(pkcs12.serialize_key_and_certificates(
            b"local-test", key, cert, None,
            serialization.BestAvailableEncryption(b"test-password")))
        self.signed = self.root / "signed.pdf"
        sign_pdf(source, self.signed, certificate, "test-password",
                 box=(40, 40, 280, 145))

    def tearDown(self):
        self.temp.cleanup()

    def test_signed_file_rejects_edits_and_save_preserves_signature_bytes(self):
        previous_level = logging.root.manager.disable
        logging.disable(logging.CRITICAL)
        try:
            before = verify_signatures(self.signed)
        finally:
            logging.disable(previous_level)
        self.assertEqual(len(before), 1)
        self.assertTrue(before[0]["intact"])
        self.assertTrue(before[0]["valid"])
        self.assertFalse(before[0]["trusted"])
        original_bytes = self.signed.read_bytes()
        document = PdfDocument(self.signed)
        try:
            self.assertTrue(document.is_signed)
            with self.assertRaisesRegex(PermissionError, "数字签名文档为只读"):
                document.rotate_pages([0], 90)
            with self.assertRaisesRegex(PermissionError, "数字签名文档为只读"):
                document.set_metadata(title="Changed")
            with self.assertRaises(PermissionError):
                document.save_protected(self.root / "protected.pdf", "long-enough")
            self.assertFalse(document.dirty)
            self.assertFalse(document.can_undo)
            self.assertEqual(document.save(), self.signed.resolve())
            self.assertEqual(self.signed.read_bytes(), original_bytes)
            copied = document.save(self.root / "signed-copy.pdf")
            self.assertEqual(copied.read_bytes(), original_bytes)
            previous_level = logging.root.manager.disable
            logging.disable(logging.CRITICAL)
            try:
                self.assertTrue(verify_signatures(copied)[0]["intact"])
            finally:
                logging.disable(previous_level)
        finally:
            document.close()

    def test_custom_visible_signature_appearance_keeps_cms_signature_valid(self):
        custom = self.root / "custom-appearance.pdf"
        source_bytes = (self.root / "source.pdf").read_bytes()
        sign_pdf(
            self.root / "source.pdf", custom, self.root / "local.p12",
            "test-password", page=0, box=(40, 40, 280, 145),
            field_name="ApprovalSignature", signer_name="Research Signer",
            reason="Approve review copy", appearance={
                "font_size": 12, "text_color": [0.05, 0.22, 0.48],
                "border_color": [0.1, 0.55, 0.35], "border_width": 4,
                "background_opacity": 0.15,
            },
        )
        self.assertEqual((self.root / "source.pdf").read_bytes(), source_bytes)
        previous_level = logging.root.manager.disable
        logging.disable(logging.CRITICAL)
        try:
            results = verify_signatures(custom)
        finally:
            logging.disable(previous_level)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["field"], "ApprovalSignature")
        self.assertTrue(results[0]["intact"])
        self.assertTrue(results[0]["valid"])
        document = PdfDocument(custom)
        try:
            self.assertTrue(document.is_signed)
            with pdf.open(self.root / "source.pdf") as unsigned, pdf.open(custom) as signed:
                before = unsigned[0].get_pixmap(alpha=False).samples
                after = signed[0].get_pixmap(alpha=False).samples
            self.assertNotEqual(before, after)
        finally:
            document.close()

    def test_invalid_signature_appearance_is_rejected_without_output(self):
        output = self.root / "invalid-appearance.pdf"
        with self.assertRaisesRegex(ValueError, "字号"):
            sign_pdf(
                self.root / "source.pdf", output, self.root / "local.p12",
                "test-password", appearance={"font_size": 32},
            )
        self.assertFalse(output.exists())

    def test_digital_signature_dialog_returns_validated_field_and_style(self):
        dialog = DigitalSignatureDialog(current_page=2)
        dialog.signer_name.setText("Research Signer")
        dialog.reason.setText("Approve review copy")
        dialog.font_size.setValue(12)
        dialog.border_width.setValue(4)
        dialog.background_opacity.setValue(15)
        specification = dialog.specification()
        self.assertEqual(specification["field_name"], "Signature1")
        self.assertEqual(specification["signer_name"], "Research Signer")
        self.assertEqual(specification["reason"], "Approve review copy")
        self.assertEqual(specification["appearance"]["font_size"], 12)
        self.assertEqual(specification["appearance"]["border_width"], 4)
        self.assertEqual(specification["appearance"]["background_opacity"], 0.15)
        dialog.field_name.clear()
        self.assertFalse(dialog.accept_button.isEnabled())
        dialog.deleteLater()
        self.app.processEvents()

    def test_main_window_signs_with_configured_appearance_and_reopens_read_only(self):
        window = MainWindow()
        window.document = PdfDocument(self.root / "source.pdf")
        window.page_number = 0
        window._rebuild_thumbnails()
        output = self.root / "configured-visible-signature.pdf"

        def accept_appearance(dialog):
            dialog.field_name.setText("ReviewApproval")
            dialog.signer_name.setText("Research Signer")
            dialog.reason.setText("Approve review copy")
            dialog.font_size.setValue(12)
            dialog.border_width.setValue(3)
            dialog.left.setValue(90)
            dialog.top.setValue(180)
            dialog.box_width.setValue(180)
            dialog.box_height.setValue(85)
            return QDialog.DialogCode.Accepted

        try:
            with patch("pdf_studio.ui.main_window.QFileDialog.getOpenFileName",
                       return_value=(str(self.root / "local.p12"), "")), \
                 patch("pdf_studio.ui.main_window.QFileDialog.getSaveFileName",
                       return_value=(str(output), "")), \
                 patch("pdf_studio.ui.main_window.QInputDialog.getText",
                       return_value=("test-password", True)), \
                 patch("pdf_studio.ui.main_window.DigitalSignatureDialog.exec",
                       new=accept_appearance), \
                 patch("pdf_studio.ui.main_window.QMessageBox.information"):
                window.sign_document()

            self.assertEqual(window.document.path, output.resolve())
            self.assertTrue(window.document.is_signed)
            previous_level = logging.root.manager.disable
            logging.disable(logging.CRITICAL)
            try:
                result, = verify_signatures(output)
            finally:
                logging.disable(previous_level)
            self.assertEqual(result["field"], "ReviewApproval")
            self.assertTrue(result["intact"])
            self.assertTrue(result["valid"])
            with pdf.open(output) as signed:
                widget, = list(signed[0].widgets())
                expected = (90, 180, 270, 265)
                for actual, requested in zip(widget.rect, expected):
                    self.assertAlmostEqual(actual, requested, places=2)
        finally:
            if window.document:
                window.document.close()
                window.document = None
            window._recovery_timer.stop()
            window._reading_state_timer.stop()
            window.close()
            window.deleteLater()
            self.app.processEvents()

    def test_signature_page_preview_drag_resize_and_cancel_preserve_source(self):
        document = PdfDocument(self.root / "source.pdf")
        self.addCleanup(document.close)
        before = (self.root / "source.pdf").read_bytes()
        before_revision = document._revision
        before_page = document._document[0].get_pixmap(alpha=False).samples
        dialog = DigitalSignatureDialog(document=document)
        self.addCleanup(dialog.deleteLater)
        dialog.show()
        self.app.processEvents()
        preview = dialog.page_preview
        self.assertFalse(preview.image.isNull())
        start = preview.widget_point((70, 130)).toPoint()
        finish = preview.widget_point((290, 230)).toPoint()
        QTest.mousePress(preview, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(preview, finish)
        QTest.mouseRelease(preview, Qt.MouseButton.LeftButton, pos=finish)
        selected = dialog.specification()["display_box"]
        for actual, expected in zip(selected, (70, 130, 290, 230)):
            self.assertAlmostEqual(actual, expected, delta=2)
        start = preview.widget_point((selected[2], selected[3])).toPoint()
        finish = preview.widget_point((335, 275)).toPoint()
        QTest.mousePress(preview, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(preview, finish)
        QTest.mouseRelease(preview, Qt.MouseButton.LeftButton, pos=finish)
        resized = dialog.specification()["display_box"]
        self.assertAlmostEqual(resized[2], 335, delta=2)
        self.assertAlmostEqual(resized[3], 275, delta=2)
        start = preview.widget_point((160, 190)).toPoint()
        finish = preview.widget_point((190, 225)).toPoint()
        QTest.mousePress(preview, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(preview, finish)
        QTest.mouseRelease(preview, Qt.MouseButton.LeftButton, pos=finish)
        moved = dialog.specification()["display_box"]
        self.assertAlmostEqual(moved[0] - resized[0], 30, delta=2)
        self.assertAlmostEqual(moved[1] - resized[1], 35, delta=2)
        dialog.left.setValue(410)
        self.assertFalse(dialog.accept_button.isEnabled())
        self.assertIn("超出页面", dialog.placement_error.text())
        with self.assertRaisesRegex(ValueError, "超出页面"):
            dialog.specification()
        dialog.reject()
        self.assertEqual((self.root / "source.pdf").read_bytes(), before)
        self.assertEqual(document._revision, before_revision)
        self.assertEqual(document._document[0].get_pixmap(alpha=False).samples, before_page)
        self.assertFalse(document.dirty)
        self.assertFalse(document.can_undo)

    def test_main_window_signing_cancel_or_save_failure_preserves_pending_changes(self):
        window = MainWindow()
        window.document = PdfDocument(self.root / "source.pdf")
        window.document.rotate_pages([0], 90)
        window._rebuild_thumbnails()
        original = window.document.path.read_bytes()
        output = self.root / "existing-signed-output.pdf"
        output.write_bytes(b"existing output")
        try:
            with patch.object(window, "_resolve_pending_inline_edits", return_value=False), \
                 patch("pdf_studio.ui.main_window.QFileDialog.getOpenFileName") as choose:
                window.sign_document()
                choose.assert_not_called()
            with patch("pdf_studio.ui.main_window.QFileDialog.getOpenFileName",
                       return_value=(str(self.root / "local.p12"), "")), \
                 patch("pdf_studio.ui.main_window.QInputDialog.getText",
                       return_value=("test-password", True)), \
                 patch("pdf_studio.ui.main_window.DigitalSignatureDialog.exec",
                       return_value=QDialog.DialogCode.Rejected), \
                 patch("pdf_studio.ui.main_window.QFileDialog.getSaveFileName") as choose:
                window.sign_document()
                choose.assert_not_called()
            for failure in (False, True):
                with self.subTest(save_failure=failure):
                    with patch("pdf_studio.ui.main_window.QFileDialog.getOpenFileName",
                               return_value=(str(self.root / "local.p12"), "")), \
                         patch("pdf_studio.ui.main_window.QFileDialog.getSaveFileName",
                               return_value=(str(output), "")), \
                         patch("pdf_studio.ui.main_window.QInputDialog.getText",
                               return_value=("test-password", True)), \
                         patch("pdf_studio.ui.main_window.DigitalSignatureDialog.exec",
                               return_value=QDialog.DialogCode.Accepted), \
                         patch("pdf_studio.ui.main_window.QMessageBox.question",
                               return_value=QMessageBox.StandardButton.Save), \
                         patch("pdf_studio.ui.main_window.QMessageBox.critical") as error, \
                         patch.object(window, "_save_document_to", return_value=None,
                                      side_effect=OSError("disk failure") if failure else None), \
                         patch("pdf_studio.ui.main_window.sign_pdf") as sign:
                        window.sign_document()
                        sign.assert_not_called()
                        self.assertEqual(error.call_count, int(failure))
                    self.assertTrue(window.document.dirty)
                    self.assertTrue(window.document.can_undo)
                    self.assertEqual(window.document.page_rotation(0), 90)
                    self.assertEqual(window.document.path.read_bytes(), original)
                    self.assertEqual(output.read_bytes(), b"existing output")
        finally:
            window.document.close()
            window.document = None
            window._recovery_timer.stop()
            window._reading_state_timer.stop()
            window.close()
            window.deleteLater()
            self.app.processEvents()

    def test_display_box_coordinates_on_cropped_rotated_pages_and_invalid_bounds(self):
        selected = pdf.Rect(60, 90, 240, 170)
        for rotation in (0, 90, 180, 270):
            with self.subTest(rotation=rotation):
                source = self.root / f"cropped-{rotation}.pdf"
                output = self.root / f"placed-{rotation}.pdf"
                with pdf.open(self.root / "source.pdf") as raw:
                    raw[0].set_cropbox(pdf.Rect(40, 60, 390, 560))
                    raw[0].set_rotation(rotation)
                    raw.save(source)
                original_bytes = source.read_bytes()
                sign_pdf(source, output, self.root / "local.p12", "test-password",
                         display_box=selected)
                self.assertEqual(source.read_bytes(), original_bytes)
                with pdf.open(output) as signed:
                    page = signed[0]
                    self.assertEqual(page.rotation, rotation)
                    self.assertEqual(page.cropbox, pdf.Rect(40, 60, 390, 560))
                    widget, = list(page.widgets())
                    displayed = widget.rect * page.rotation_matrix
                    for actual, expected in zip(displayed, selected):
                        self.assertAlmostEqual(actual, expected, delta=0.01)
                    with pdf.open(source) as original:
                        before = original[0].get_pixmap(alpha=False)
                    after = page.get_pixmap(alpha=False)
                    changed = []
                    for y in range(after.height):
                        for x in range(after.width):
                            offset = (y * after.width + x) * 3
                            if before.samples_mv[offset:offset + 3] != after.samples_mv[offset:offset + 3]:
                                changed.append((x, y))
                    self.assertTrue(changed)
                    self.assertTrue(all(selected.x0 - 2 <= x <= selected.x1 + 2
                                        and selected.y0 - 2 <= y <= selected.y1 + 2
                                        for x, y in changed))
                previous_level = logging.root.manager.disable
                logging.disable(logging.CRITICAL)
                try:
                    result, = verify_signatures(output)
                finally:
                    logging.disable(previous_level)
                self.assertTrue(result["intact"])
                self.assertTrue(result["valid"])
        rejected = self.root / "out-of-bounds.pdf"
        rejected.write_bytes(b"existing output")
        for invalid in ((-1, 10, 100, 50), (10, 10, 600, 70),
                        (30, 40, 20, 70), (0, 0, float("nan"), 70)):
            with self.assertRaisesRegex(ValueError, "签名框"):
                sign_pdf(source, rejected, self.root / "local.p12", "test-password",
                         display_box=invalid, overwrite=True)
            self.assertEqual(rejected.read_bytes(), b"existing output")

    def test_ribbon_disables_edit_tools_but_keeps_verification_and_reading(self):
        window = MainWindow()
        window.document = PdfDocument(self.signed)
        window._refresh_actions()
        enabled = {label: button.isEnabled() for button, label in window._ribbon_tools}
        self.assertFalse(enabled["数字签名"])
        self.assertFalse(enabled["旋转文档"])
        self.assertFalse(enabled["点击表单"])
        self.assertTrue(enabled["验证签名"])
        self.assertTrue(enabled["查找文本"])
        self.assertTrue(enabled["阅读模式"])
        window.document.close()
        window.document = None
        window._recovery_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
