"""Offline speech command construction and page-range selection."""
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from pdf_studio.ui.local_speech import LocalSpeechPlayer, SpeechDialog


class LocalSpeechTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_mac_command_uses_argument_list_and_local_voice(self):
        text = '中文; $(touch /tmp/should-not-run) "quoted"'
        program, arguments = LocalSpeechPlayer.command(
            text, voice="Tingting", rate=230, platform="darwin")
        self.assertEqual(program, "/usr/bin/say")
        self.assertEqual(arguments, ["-r", "230", "-v", "Tingting", text])

    def test_linux_command_uses_installed_offline_binary(self):
        with patch("pdf_studio.ui.local_speech.shutil.which",
                   side_effect=lambda name: "/usr/bin/espeak-ng" if name == "espeak-ng" else None):
            program, arguments = LocalSpeechPlayer.command(
                "read this", rate=250, platform="linux")
        self.assertEqual(program, "/usr/bin/espeak-ng")
        self.assertEqual(arguments, ["-s", "250", "read this"])

    def test_dialog_selects_current_remaining_and_explicit_ranges(self):
        with patch("pdf_studio.ui.local_speech.local_voices",
                   return_value=[("系统默认", ""), ("普通话", "Tingting")]):
            dialog = SpeechDialog(9, 3, has_selection=True)
            self.assertEqual(dialog.selection()["scope"], "selection")
            dialog.scope.setCurrentIndex(dialog.scope.findData("remaining"))
            self.assertEqual(dialog.selection()["pages"], [3, 4, 5, 6, 7, 8])
            dialog.scope.setCurrentIndex(dialog.scope.findData("range"))
            dialog.page_range.setText("2,5-6")
            self.assertEqual(dialog.selection()["pages"], [1, 4, 5])
            dialog.deleteLater()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
