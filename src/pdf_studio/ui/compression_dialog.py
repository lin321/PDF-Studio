"""Background image compression and before/after preview dialog."""
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Lock

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout,
    QHBoxLayout, QLabel, QProgressBar, QPushButton, QSpinBox, QVBoxLayout,
)
from pdf_studio.core.worker_process import worker_command

class CompressionPreviewWorker(QThread):
    stage_changed = Signal(str)
    result_ready = Signal(object)

    def __init__(self, data, dpi, quality, password, page_number, parent=None):
        super().__init__(parent)
        self.data = data
        self.dpi = dpi
        self.quality = quality
        self.password = password
        self.page_number = page_number
        self._canceled = Event()
        self._process_lock = Lock()
        self._process = None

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
            with TemporaryDirectory(prefix="pdf-studio-compress-") as temporary:
                directory = Path(temporary)
                if self._canceled.is_set():
                    return
                (directory / "source.pdf").write_bytes(self.data)
                self.stage_changed.emit("正在压缩图片并校验页面预览…")
                request = json.dumps(dict(dpi=self.dpi, quality=self.quality,
                                          page_number=self.page_number, password=self.password)).encode()
                with self._process_lock:
                    if self._canceled.is_set():
                        return
                    self._process = subprocess.Popen(
                        worker_command("compression_worker", directory),
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    process = self._process
                process.communicate(input=request)
                if self._canceled.is_set():
                    return
                report = directory / "report.json"
                if not report.exists():
                    raise RuntimeError("压缩进程退出，未生成有效结果，请重新尝试")
                result = json.loads(report.read_text(encoding="utf-8"))
                if not result.get("error"):
                    for key, name in (("pdf", "result.pdf"), ("before_preview", "before.png"),
                                      ("after_preview", "after.png")):
                        result[key] = (directory / name).read_bytes()
                self.result_ready.emit(result)
        except Exception as error:
            self.result_ready.emit({"error": str(error)})
        finally:
            with self._process_lock:
                self._process = None


class CompressionDialog(QDialog):
    def __init__(self, data, page_number=0, password="", parent=None):
        super().__init__(parent)
        self.setWindowTitle("压缩 PDF")
        self.resize(700, 540)
        self.source_data = bytes(data)
        self.page_number = int(page_number)
        self.password = password
        self.compressed_pdf = None
        self.worker = None
        self._cancel_requested = False
        self._worker_result = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(12)
        description = QLabel(
            "只重采样 PDF 内的图片。矢量文字和页面结构会保留；结果经检查后才应用，并可撤销。")
        description.setWordWrap(True)
        layout.addWidget(description)

        settings = QFormLayout()
        self.dpi = QSpinBox()
        self.dpi.setRange(72, 600)
        self.dpi.setValue(160)
        settings.addRow("图片目标分辨率（DPI）", self.dpi)
        self.quality = QSpinBox()
        self.quality.setRange(20, 100)
        self.quality.setValue(75)
        settings.addRow("JPEG 图片质量", self.quality)
        layout.addLayout(settings)

        self.size_summary = QLabel(f"当前 PDF：{self._format_size(len(self.source_data))}")
        layout.addWidget(self.size_summary)
        previews = QHBoxLayout()
        self.before_preview, self.after_preview = QLabel(), QLabel()
        for title, label in (("原页面", self.before_preview), ("压缩预览", self.after_preview)):
            column = QVBoxLayout()
            column.addWidget(QLabel(title))
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setMinimumSize(300, 290)
            label.setStyleSheet("background:#edf0f4; border:1px solid #d8dee8")
            column.addWidget(label)
            previews.addLayout(column)
        layout.addLayout(previews, 1)

        self.status = QLabel("调整参数后，生成准确的大小和页面预览。")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.hide()
        layout.addWidget(self.progress)

        self.buttons = QDialogButtonBox()
        self.preview_button = self.buttons.addButton("生成预览", QDialogButtonBox.ButtonRole.ActionRole)
        self.apply_button = self.buttons.addButton("应用压缩", QDialogButtonBox.ButtonRole.AcceptRole)
        self.cancel_button = self.buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        self.apply_button.setEnabled(False)
        self.preview_button.clicked.connect(self.start_preview)
        self.apply_button.clicked.connect(self.accept)
        self.cancel_button.clicked.connect(self.reject)
        layout.addWidget(self.buttons)
        self.dpi.valueChanged.connect(self._settings_changed)
        self.quality.valueChanged.connect(self._settings_changed)

    @staticmethod
    def _format_size(value):
        value = float(value)
        if value >= 1024 * 1024:
            return f"{value / (1024 * 1024):.2f} MiB"
        if value >= 1024:
            return f"{value / 1024:.1f} KiB"
        return f"{int(value)} B"

    def _settings_changed(self):
        if self.worker is not None and self.worker.isRunning():
            self._cancel_requested = True
            self.worker.cancel()
            self.status.setText("参数已更改；正在停止旧预览…")
            return
        self.compressed_pdf = None
        self.apply_button.setEnabled(False)
        self.after_preview.clear()
        self.size_summary.setText(f"当前 PDF：{self._format_size(len(self.source_data))}")
        self.status.setText("参数已更改；请重新生成预览。")

    def start_preview(self):
        if self.worker is not None and self.worker.isRunning():
            return
        self._cancel_requested = False
        self.compressed_pdf = None
        self.apply_button.setEnabled(False)
        self.preview_button.setEnabled(False)
        self.dpi.setEnabled(False)
        self.quality.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.status.setText("正在准备压缩预览…")
        self.progress.show()
        self.worker = CompressionPreviewWorker(
            self.source_data, self.dpi.value(), self.quality.value(), self.password,
            self.page_number, self)
        self.worker.stage_changed.connect(self.status.setText)
        self.worker.result_ready.connect(self._store_worker_result)
        self.worker.finished.connect(self._finish_preview)
        self.worker.start()

    def _store_worker_result(self, result):
        self._worker_result = result

    def _finish_preview(self):
        worker, self.worker = self.worker, None
        worker.deleteLater()
        self.progress.hide()
        self.preview_button.setEnabled(True)
        self.dpi.setEnabled(True)
        self.quality.setEnabled(True)
        if self._cancel_requested:
            self._worker_result = None
            self.reject()
            return
        result = getattr(self, "_worker_result", {})
        self._worker_result = None
        if not result or result.get("error"):
            self.status.setText(result.get("error", "无法生成压缩预览"))
            return
        self.compressed_pdf = result["pdf"]
        for label, key in ((self.before_preview, "before_preview"),
                           (self.after_preview, "after_preview")):
            image = QImage.fromData(result[key])
            label.setPixmap(QPixmap.fromImage(image).scaled(
                320, 285, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation))
        before, after = result["before_size"], result["after_size"]
        if after < before:
            saved = before - after
            percent = saved * 100 / before if before else 0
            self.size_summary.setText(
                f"压缩前 {self._format_size(before)} → 压缩后 {self._format_size(after)}；"
                f"减少 {self._format_size(saved)}（{percent:.1f}%）")
            self.status.setText("预览已校验。应用后可用一次撤销恢复。")
            self.apply_button.setEnabled(True)
        else:
            self.size_summary.setText(
                f"压缩前 {self._format_size(before)} → 压缩后 {self._format_size(after)}")
            self.status.setText("压缩结果没有减小文件体积，调整参数后重新预览。")

    def accept(self):
        if self.compressed_pdf is not None and self.apply_button.isEnabled():
            super().accept()

    def reject(self):
        if self.worker is not None and self.worker.isRunning():
            self._cancel_requested = True
            self.worker.cancel()
            self.status.setText("正在停止压缩并清理临时结果…")
            self.cancel_button.setEnabled(False)
            return
        super().reject()
