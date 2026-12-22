"""Review a crash-recovery snapshot before saving a separate local copy."""
from datetime import datetime
from pathlib import Path

import pymupdf as pdf
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QVBoxLayout,
)


class RecoveryPreviewDialog(QDialog):
    def __init__(self, snapshot_path, recovery_record, parent=None):
        super().__init__(parent)
        self.snapshot_path = Path(snapshot_path)
        self.recovery_record = dict(recovery_record)
        self.setWindowTitle("预览本地恢复副本")
        self.resize(620, 590)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(12)

        title = QLabel("恢复未保存的 PDF")
        title.setStyleSheet("font-size:19px;font-weight:650;color:#253044")
        layout.addWidget(title)
        form = QFormLayout()
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)
        layout.addLayout(form)
        self.original_path = QLabel(str(recovery_record.get("original", "未知路径")))
        self.original_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.original_path.setWordWrap(True)
        form.addRow("原始文件：", self.original_path)
        try:
            modified = datetime.fromisoformat(recovery_record.get("saved_at", "")).astimezone()
        except (ValueError, TypeError):
            modified = datetime.fromtimestamp(self.snapshot_path.stat().st_mtime).astimezone()
        form.addRow("恢复时间：", QLabel(modified.strftime("%Y-%m-%d %H:%M:%S %Z")))
        form.addRow("恢复页码：", QLabel(str(int(recovery_record.get("page", 0)) + 1)))
        form.addRow("副本大小：", QLabel(self._format_size(self.snapshot_path.stat().st_size)))

        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(400, 330)
        self.preview.setStyleSheet("background:#edf0f4;border:1px solid #d8dee8")
        layout.addWidget(self.preview, 1)
        self.document_summary = QLabel()
        self.document_summary.setWordWrap(True)
        layout.addWidget(self.document_summary)
        self._load_preview()

        note = QLabel("保存将创建一个单独的本地文件，不会覆盖原始 PDF 或恢复记录。")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.buttons = QDialogButtonBox()
        self.save_copy = self.buttons.addButton(
            "保存恢复副本…", QDialogButtonBox.ButtonRole.AcceptRole)
        self.cancel = self.buttons.addButton(
            "取消", QDialogButtonBox.ButtonRole.RejectRole)
        self.save_copy.clicked.connect(self.accept)
        self.cancel.clicked.connect(self.reject)
        layout.addWidget(self.buttons)

    @staticmethod
    def _format_size(value):
        if value >= 1024 * 1024:
            return f"{value / (1024 * 1024):.2f} MiB"
        return f"{value / 1024:.1f} KiB"

    def _load_preview(self):
        with pdf.open(self.snapshot_path) as raw:
            if raw.is_encrypted:
                self.preview.setText("此恢复副本已加密。保存副本后，打开时会请求 PDF 密码。")
                self.document_summary.setText("页面预览将在正常打开流程中解锁后显示。")
                return
            if not raw.page_count:
                raise ValueError("恢复副本不包含页面")
            metadata = raw.metadata or {}
            label = f"{raw.page_count} 页"
            if metadata.get("title"):
                label += f" · {metadata['title']}"
            self.document_summary.setText(label)
            pixmap = raw[0].get_pixmap(matrix=pdf.Matrix(1, 1), alpha=False)
            image = QImage(pixmap.samples_mv, pixmap.width, pixmap.height, pixmap.stride,
                           QImage.Format.Format_RGB888).copy()
            self.preview.setPixmap(QPixmap.fromImage(image).scaled(
                550, 330, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation))
