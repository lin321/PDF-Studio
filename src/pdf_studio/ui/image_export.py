"""Local export workflow for visible image objects in a PDF."""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)


class ExtractImagesDialog(QDialog):
    FORMATS = (
        ("保持原格式", "original"),
        ("PNG（保留透明度）", "png"),
        ("JPG（白色背景）", "jpg"),
        ("BMP", "bmp"),
        ("TIF", "tif"),
    )

    def __init__(self, items, output_directory, parent=None):
        super().__init__(parent)
        self.items = [dict(item) for item in items]
        self.setWindowTitle("提取图片")
        self.resize(650, 520)
        self.setStyleSheet("""
            QDialog { background:#fff; }
            QLabel#title { color:#202733; font-size:18px; font-weight:700; }
            QLabel#hint { color:#758092; font-size:12px; }
            QLineEdit, QComboBox { min-height:30px; border:1px solid #d8dee8;
                border-radius:6px; padding:0 8px; background:#fff; }
            QPushButton { min-height:31px; padding:0 12px; border:1px solid #d8dee8;
                border-radius:6px; background:#fff; }
            QPushButton#primary { background:#cf2d69; border-color:#cf2d69; color:#fff; }
        """)
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(10)
        title = QLabel("提取 PDF 中的图片")
        title.setObjectName("title")
        root.addWidget(title)
        hint = QLabel("按页面中的实际图片对象列出；重复使用的图片会分别显示。PNG 可保留透明度。")
        hint.setObjectName("hint")
        root.addWidget(hint)

        self.select_all = QCheckBox("全选")
        self.select_all.setChecked(bool(self.items))
        root.addWidget(self.select_all)
        self.table = QTableWidget(len(self.items), 4)
        self.table.setHorizontalHeaderLabels(["导出", "页码", "像素尺寸", "原格式"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setColumnWidth(0, 64)
        self.table.setColumnWidth(1, 90)
        self.table.setColumnWidth(2, 150)
        self.table.horizontalHeader().setStretchLastSection(True)
        for row, item in enumerate(self.items):
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            check.setCheckState(Qt.CheckState.Checked)
            check.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, 0, check)
            self.table.setItem(row, 1, QTableWidgetItem(str(item["page"] + 1)))
            self.table.setItem(row, 2, QTableWidgetItem(
                f"{item['width']} × {item['height']}"))
            suffix = item["extension"].upper()
            if item.get("has_mask"):
                suffix += "（含透明蒙版）"
            self.table.setItem(row, 3, QTableWidgetItem(suffix))
        root.addWidget(self.table, 1)
        self.select_all.toggled.connect(self._set_all)
        self.table.itemChanged.connect(self._sync_all)

        output_row = QHBoxLayout()
        output_row.addWidget(QLabel("保存到："))
        self.directory = QLineEdit(str(Path(output_directory).expanduser()))
        self.directory.textChanged.connect(self._refresh_summary)
        output_row.addWidget(self.directory, 1)
        self.browse = QPushButton("选择文件夹…")
        self.browse.clicked.connect(self._choose_directory)
        output_row.addWidget(self.browse)
        root.addLayout(output_row)

        format_row = QHBoxLayout()
        format_row.addWidget(QLabel("输出格式："))
        self.format = QComboBox()
        for label, value in self.FORMATS:
            self.format.addItem(label, value)
        self.format.setCurrentIndex(1)
        format_row.addWidget(self.format)
        format_row.addStretch(1)
        self.summary = QLabel()
        format_row.addWidget(self.summary)
        root.addLayout(format_row)

        buttons = QDialogButtonBox()
        cancel = buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        self.export_button = buttons.addButton(
            "开始提取", QDialogButtonBox.ButtonRole.AcceptRole)
        self.export_button.setObjectName("primary")
        cancel.clicked.connect(self.reject)
        self.export_button.clicked.connect(self._accept_if_valid)
        root.addWidget(buttons)
        self._refresh_summary()

    def _set_all(self, checked):
        self.table.blockSignals(True)
        for row in range(self.table.rowCount()):
            self.table.item(row, 0).setCheckState(
                Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self.table.blockSignals(False)
        self._refresh_summary()

    def _sync_all(self, _item):
        count = sum(self.table.item(row, 0).checkState() == Qt.CheckState.Checked
                    for row in range(self.table.rowCount()))
        self.select_all.blockSignals(True)
        self.select_all.setChecked(count == len(self.items) and bool(self.items))
        self.select_all.blockSignals(False)
        self._refresh_summary()

    def _choose_directory(self):
        directory = QFileDialog.getExistingDirectory(
            self, "选择图片保存文件夹", self.directory.text().strip())
        if directory:
            self.directory.setText(directory)

    def _refresh_summary(self):
        count = sum(self.table.item(row, 0).checkState() == Qt.CheckState.Checked
                    for row in range(self.table.rowCount()))
        self.summary.setText(f"已选 {count} 张图片")
        self.export_button.setEnabled(
            count > 0 and bool(self.directory.text().strip())
            and Path(self.directory.text().strip()).is_dir())

    def specification(self):
        selected = [dict(self.items[row]) for row in range(len(self.items))
                    if self.table.item(row, 0).checkState() == Qt.CheckState.Checked]
        directory = Path(self.directory.text().strip()).expanduser().resolve()
        if not selected:
            raise ValueError("请至少选择一张图片")
        if not directory.is_dir():
            raise ValueError("请选择有效的本地保存文件夹")
        return {"items": selected, "directory": directory,
                "format": self.format.currentData()}

    def _accept_if_valid(self):
        try:
            self.specification()
        except (OSError, ValueError) as error:
            self.summary.setText(str(error))
            return
        self.accept()
