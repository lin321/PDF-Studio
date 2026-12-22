import sys
import unittest
from unittest.mock import patch

from pdf_studio.core.worker_process import run_worker, worker_command


class WorkerProcessTests(unittest.TestCase):
    def test_source_worker_command_uses_python_module(self):
        with patch.object(sys, "frozen", False, create=True), patch.object(
                sys, "executable", "/python"):
            self.assertEqual(
                worker_command("file_save_worker", "/tmp/job"),
                ["/python", "-m", "pdf_studio.core.file_save_worker", "/tmp/job"],
            )

    def test_frozen_worker_command_relaunches_application(self):
        with patch.object(sys, "frozen", True, create=True), patch.object(
                sys, "executable", "/Applications/PDF-Studio.app/Contents/MacOS/PDF-Studio"):
            self.assertEqual(
                worker_command("compression_worker", "/tmp/job"),
                ["/Applications/PDF-Studio.app/Contents/MacOS/PDF-Studio",
                 "--pdf-studio-worker", "compression_worker", "/tmp/job"],
            )

    def test_unknown_worker_is_rejected(self):
        with self.assertRaises(ValueError):
            worker_command("arbitrary_module", "/tmp/job")
        with self.assertRaises(ValueError):
            run_worker("arbitrary_module", "/tmp/job")


if __name__ == "__main__":
    unittest.main()
