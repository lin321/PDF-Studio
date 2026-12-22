"""Cancellable process-backed staging for local PDF saves."""
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Lock

from PySide6.QtCore import QThread, Signal
from pdf_studio.core.worker_process import worker_command


class PdfSaveWorker(QThread):
    stage_changed = Signal(str)
    result_ready = Signal(object)

    def __init__(self, data, destination, password="", parent=None):
        super().__init__(parent)
        self.data = bytes(data)
        self.destination = Path(destination).resolve()
        self.password = password
        self._canceled = Event()
        self._process_lock = Lock()
        self._process = None
        self._temporary = None
        self.staged_path = None

    def cancel(self):
        self._canceled.set()
        with self._process_lock:
            if self._process is not None and self._process.poll() is None:
                try:
                    self._process.kill()
                except ProcessLookupError:
                    pass

    def run(self):
        try:
            if not self.destination.parent.is_dir():
                raise FileNotFoundError("目标文件夹不存在")
            self.stage_changed.emit("正在准备本地保存文件…")
            self._temporary = TemporaryDirectory(
                prefix=".pdf-studio-save-stage-", dir=self.destination.parent)
            directory = Path(self._temporary.name)
            (directory / "source.pdf").write_bytes(self.data)
            if self._canceled.is_set():
                return
            request = json.dumps({"password": self.password}).encode()
            self.stage_changed.emit("正在写入并校验 PDF…")
            with self._process_lock:
                if self._canceled.is_set():
                    return
                self._process = subprocess.Popen(
                    worker_command("file_save_worker", directory),
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                process = self._process
            process.communicate(input=request)
            if self._canceled.is_set():
                return
            report_path = directory / "report.json"
            if not report_path.is_file():
                raise RuntimeError("保存进程未生成有效结果")
            result = json.loads(report_path.read_text(encoding="utf-8"))
            if result.get("error"):
                raise OSError(result["error"])
            self.staged_path = directory / result["stage_file"]
            if not self.staged_path.is_file() or self.staged_path.stat().st_size != result["size"]:
                raise RuntimeError("保存临时文件校验失败")
            self.result_ready.emit(result)
        except Exception as error:
            self._cleanup()
            self.result_ready.emit({"error": str(error)})
        finally:
            with self._process_lock:
                self._process = None
            if self._canceled.is_set():
                self._cleanup()

    def commit(self):
        if self.isRunning() or self._canceled.is_set() or self.staged_path is None:
            raise RuntimeError("保存结果尚未准备好")
        # The private stage directory is on the destination volume so the final
        # replacement is atomic and the previous file survives any earlier error.
        import os
        os.replace(self.staged_path, self.destination)
        self._cleanup()
        return self.destination

    def _cleanup(self):
        if self._temporary is not None:
            temporary, self._temporary = self._temporary, None
            temporary.cleanup()
        self.staged_path = None

    def cleanup(self):
        self._cleanup()
