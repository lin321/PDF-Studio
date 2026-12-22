"""Print selected PDF pages in the order requested by the print dialog."""

import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage, QPageLayout, QPageRanges, QPageSize, QPainter
from PySide6.QtPrintSupport import QPrinter, QPrinterInfo
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFormLayout, QGridLayout,
    QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox, QVBoxLayout,
)

from pdf_studio.ui.page_replacement import PAGE_DIALOG_STYLE


_PAPER_LABELS = {
    "A3": "A3（297 × 420 毫米）", "A4": "A4（210 × 297 毫米）",
    "A5": "A5（148 × 210 毫米）", "B5": "B5（176 × 250 毫米）",
    "Letter": "美式信纸（8.5 × 11 英寸）", "Legal": "美式法律纸（8.5 × 14 英寸）",
    "Executive": "行政纸（7.25 × 10.5 英寸）",
}


def parse_print_ranges(text, page_count):
    """Parse a localized page-range field and return sorted zero-based pages."""
    value = text.strip()
    if not value:
        raise ValueError("请输入要打印的页码，例如 1-3,5")
    pages = set()
    for part in value.split(","):
        match = re.fullmatch(r"\s*(\d+)\s*(?:-\s*(\d+)\s*)?", part)
        if not match:
            raise ValueError("页码格式不正确，请使用 1-3,5 这样的格式")
        first = int(match.group(1))
        last = int(match.group(2) or first)
        if first < 1 or last < first or last > page_count:
            raise ValueError(f"请在 1 到 {page_count} 页之间选择有效页码")
        pages.update(range(first - 1, last))
    return sorted(pages)


class PrintSettingsDialog(QDialog):
    """Application-owned Chinese print setup, independent of OS dialog language."""

    def __init__(self, printer, page_count, current_page, selection=(), parent=None):
        super().__init__(parent)
        self.printer = printer
        self.page_count = int(page_count)
        self.current_page = int(current_page)
        self.selection = sorted(set(selection))
        self._printer_infos = QPrinterInfo.availablePrinters()
        self._paper_sizes = []
        self._accepted_pages = []
        self.setWindowTitle("打印")
        self.setStyleSheet(PAGE_DIALOG_STYLE)
        self.resize(620, 570)
        self.setMinimumWidth(560)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)
        title = QLabel("打印文档")
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        hint = QLabel(f"共 {self.page_count} 页 · 当前第 {self.current_page + 1} 页")
        hint.setObjectName("dialogHint")
        root.addWidget(hint)

        destination_group = QGroupBox("输出设备")
        destination_form = QFormLayout(destination_group)
        destination_form.setHorizontalSpacing(14)
        destination_form.setVerticalSpacing(10)
        self.destination = QComboBox()
        self.destination.setMinimumWidth(300)
        default_index = -1
        for info in self._printer_infos:
            self.destination.addItem(info.printerName(), info.printerName())
            if info.isDefault():
                default_index = self.destination.count() - 1
        self.destination.addItem("保存为 PDF 文件…", "__pdf__")
        if default_index >= 0:
            self.destination.setCurrentIndex(default_index)
        elif self._printer_infos:
            self.destination.setCurrentIndex(0)
        else:
            self.destination.insertItem(0, "系统默认打印机", "__default__")
            self.destination.setCurrentIndex(0)
        destination_form.addRow("打印机：", self.destination)
        root.addWidget(destination_group)

        page_group = QGroupBox("页面与范围")
        page_form = QFormLayout(page_group)
        page_form.setHorizontalSpacing(14)
        page_form.setVerticalSpacing(10)
        paper_row = QHBoxLayout()
        self.paper_size = QComboBox()
        self.paper_size.setMinimumWidth(220)
        layout = printer.pageLayout()
        self._populate_paper_sizes(layout.pageSize())
        paper_row.addWidget(self.paper_size, 1)
        self.orientation = QComboBox()
        self.orientation.addItem("纵向", QPageLayout.Orientation.Portrait)
        self.orientation.addItem("横向", QPageLayout.Orientation.Landscape)
        self.orientation.setCurrentIndex(0 if layout.orientation() == QPageLayout.Orientation.Portrait else 1)
        paper_row.addWidget(self.orientation)
        page_form.addRow("纸张与方向：", paper_row)

        self.range_mode = QComboBox()
        self.range_mode.addItem("全部页面", "all")
        self.range_mode.addItem("当前页面", "current")
        if self.selection:
            self.range_mode.addItem(f"所选页面（{len(self.selection)} 页）", "selection")
        self.range_mode.addItem("指定页码", "range")
        page_form.addRow("打印范围：", self.range_mode)
        range_row = QHBoxLayout()
        self.page_range = QLineEdit()
        self.page_range.setPlaceholderText("例如：1-3,5")
        self.page_range.setToolTip(f"输入 1 到 {self.page_count} 之间的页码，可用逗号分隔")
        range_row.addWidget(self.page_range, 1)
        self.range_help = QLabel(f"共 {self.page_count} 页")
        self.range_help.setObjectName("dialogHint")
        range_row.addWidget(self.range_help)
        page_form.addRow("页码：", range_row)
        root.addWidget(page_group)

        options_group = QGroupBox("打印选项")
        options = QGridLayout(options_group)
        options.setHorizontalSpacing(14)
        options.setVerticalSpacing(10)
        self.copies = QSpinBox()
        self.copies.setRange(1, 999)
        self.copies.setValue(max(1, printer.copyCount()))
        options.addWidget(QLabel("份数"), 0, 0)
        options.addWidget(self.copies, 0, 1)
        self.order = QComboBox()
        self.order.addItem("正序", QPrinter.PageOrder.FirstPageFirst)
        self.order.addItem("倒序", QPrinter.PageOrder.LastPageFirst)
        options.addWidget(QLabel("页面顺序"), 0, 2)
        options.addWidget(self.order, 0, 3)
        self.color = QComboBox()
        options.addWidget(QLabel("颜色"), 1, 0)
        options.addWidget(self.color, 1, 1)
        self.duplex = QComboBox()
        options.addWidget(QLabel("单双面"), 1, 2)
        options.addWidget(self.duplex, 1, 3)
        root.addWidget(options_group)

        self.summary = QLabel()
        self.summary.setObjectName("dialogHint")
        self.summary.setWordWrap(True)
        root.addWidget(self.summary)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_button = QPushButton("取消")
        self.print_button = QPushButton("打印")
        self.print_button.setObjectName("primary")
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.print_button)
        root.addLayout(buttons)

        self.range_mode.currentIndexChanged.connect(self._refresh_controls)
        self.destination.currentIndexChanged.connect(self._refresh_controls)
        self.page_range.textChanged.connect(self._refresh_summary)
        self.cancel_button.clicked.connect(self.reject)
        self.print_button.clicked.connect(self._accept_valid)
        self._refresh_printer_options()
        self._refresh_controls()

    @property
    def save_as_pdf(self):
        return self.destination.currentData() == "__pdf__"

    def _populate_paper_sizes(self, preferred=None):
        self.paper_size.clear()
        self._paper_sizes = []
        data = self.destination.currentData()
        info = next((item for item in self._printer_infos
                     if item.printerName() == data), None)
        sizes = info.supportedPageSizes() if info else []
        if not sizes:
            sizes = [QPageSize(identifier) for identifier in (
                QPageSize.PageSizeId.A4, QPageSize.PageSizeId.Letter,
                QPageSize.PageSizeId.Legal, QPageSize.PageSizeId.A3,
                QPageSize.PageSizeId.A5, QPageSize.PageSizeId.B5)]
        for size in sizes:
            if not size.isValid():
                continue
            name = size.key() or size.name()
            label = _PAPER_LABELS.get(name, name)
            self.paper_size.addItem(label)
            self._paper_sizes.append(size)
        match = next((index for index, size in enumerate(self._paper_sizes)
                      if preferred and size.key() == preferred.key()), 0)
        if self._paper_sizes:
            self.paper_size.setCurrentIndex(match)

    def _refresh_printer_options(self):
        data = self.destination.currentData()
        info = next((item for item in self._printer_infos
                     if item.printerName() == data), None)
        if data == "__default__":
            info = QPrinterInfo.defaultPrinter()
        self.color.clear()
        modes = info.supportedColorModes() if info and not info.isNull() else []
        if not modes:
            modes = [QPrinter.ColorMode.Color, QPrinter.ColorMode.GrayScale]
        for mode in modes:
            self.color.addItem("彩色" if mode == QPrinter.ColorMode.Color else "灰度", mode)
        current_color = info.defaultColorMode() if info and not info.isNull() else self.printer.colorMode()
        index = self.color.findData(current_color)
        if index >= 0:
            self.color.setCurrentIndex(index)

        self.duplex.clear()
        supported = info.supportedDuplexModes() if info and not info.isNull() else []
        if QPrinter.DuplexMode.DuplexNone not in supported:
            supported.insert(0, QPrinter.DuplexMode.DuplexNone)
        labels = {
            QPrinter.DuplexMode.DuplexNone: "单面",
            QPrinter.DuplexMode.DuplexLongSide: "双面（长边翻页）",
            QPrinter.DuplexMode.DuplexShortSide: "双面（短边翻页）",
        }
        for mode in supported:
            if mode in labels:
                self.duplex.addItem(labels[mode], mode)
        if info and not info.isNull():
            index = self.duplex.findData(info.defaultDuplexMode())
            if index >= 0:
                self.duplex.setCurrentIndex(index)

    def _refresh_controls(self, *_args):
        if hasattr(self, "paper_size"):
            current = self._paper_sizes[self.paper_size.currentIndex()] if self._paper_sizes else None
            self._populate_paper_sizes(current)
            self._refresh_printer_options()
        self.page_range.setEnabled(self.range_mode.currentData() == "range")
        self._refresh_summary()

    def _refresh_summary(self, *_args):
        if self.range_mode.currentData() == "all":
            summary = f"将打印全部 {self.page_count} 页"
            valid = True
        elif self.range_mode.currentData() == "current":
            summary = f"将打印第 {self.current_page + 1} 页"
            valid = True
        elif self.range_mode.currentData() == "selection":
            summary = f"将打印所选的 {len(self.selection)} 页"
            valid = bool(self.selection)
        else:
            try:
                pages = parse_print_ranges(self.page_range.text(), self.page_count)
                summary = f"将打印 {len(pages)} 页：{self.page_range.text().strip()}"
                valid = True
            except ValueError as error:
                summary = str(error)
                valid = False
        self.summary.setText(summary)
        self.print_button.setEnabled(valid and bool(self._paper_sizes))

    def _accept_valid(self):
        try:
            if self.range_mode.currentData() == "range":
                self._accepted_pages = parse_print_ranges(
                    self.page_range.text(), self.page_count)
            elif self.range_mode.currentData() == "current":
                self._accepted_pages = [self.current_page]
            elif self.range_mode.currentData() == "selection":
                self._accepted_pages = list(self.selection)
            else:
                self._accepted_pages = list(range(self.page_count))
        except ValueError as error:
            self.summary.setText(str(error))
            return
        self.accept()

    def selected_pages(self):
        return list(self._accepted_pages)

    def configure_printer(self):
        destination = self.destination.currentData()
        if destination not in ("__pdf__", "__default__"):
            self.printer.setPrinterName(destination)
        if destination == "__pdf__":
            self.printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
        else:
            self.printer.setOutputFormat(QPrinter.OutputFormat.NativeFormat)
        if self._paper_sizes:
            size = self._paper_sizes[self.paper_size.currentIndex()]
            orientation = self.orientation.currentData()
            current = self.printer.pageLayout()
            margins = current.margins(QPageLayout.Unit.Millimeter)
            page_layout = QPageLayout(size, orientation, margins, QPageLayout.Unit.Millimeter)
            self.printer.setPageLayout(page_layout)
        self.printer.setCopyCount(self.copies.value())
        self.printer.setPageOrder(self.order.currentData())
        self.printer.setColorMode(self.color.currentData())
        self.printer.setDuplex(self.duplex.currentData())
        mode = self.range_mode.currentData()
        if mode == "all":
            self.printer.setPrintRange(QPrinter.PrintRange.AllPages)
            self.printer.setPageRanges(QPageRanges())
        elif mode == "current":
            self.printer.setPrintRange(QPrinter.PrintRange.CurrentPage)
            self.printer.setPageRanges(QPageRanges())
        elif mode == "selection":
            self.printer.setPrintRange(QPrinter.PrintRange.Selection)
            self.printer.setPageRanges(QPageRanges())
        else:
            ranges = QPageRanges()
            for page in self._accepted_pages:
                ranges.addPage(page + 1)
            self.printer.setPageRanges(ranges)
            self.printer.setPrintRange(QPrinter.PrintRange.PageRange)


def print_pages(printer, count, current, selection):
    mode = printer.printRange()
    if mode == QPrinter.PrintRange.AllPages:
        pages = list(range(count))
    elif mode == QPrinter.PrintRange.CurrentPage:
        pages = [current]
    elif mode == QPrinter.PrintRange.Selection:
        pages = sorted(set(selection))
    elif mode == QPrinter.PrintRange.PageRange:
        ranges = printer.pageRanges()
        if ranges.isEmpty() or ranges.firstPage() < 1 or ranges.lastPage() > count:
            raise ValueError("请在文档页数范围内选择打印页码")
        pages = [number - 1 for number in range(ranges.firstPage(), ranges.lastPage() + 1)
                 if ranges.contains(number)]
    else:
        raise ValueError("无法识别打印范围")
    if not pages or min(pages) < 0 or max(pages) >= count:
        raise ValueError("请选择有效的打印页面")
    if printer.pageOrder() == QPrinter.PageOrder.LastPageFirst:
        pages.reverse()
    return pages


def _paint_pages(printer, document, pages, run_steps):
    painter = QPainter(printer)
    if not painter.isActive():
        raise RuntimeError("无法启动打印任务")

    def paint(index):
        number = pages[index]
        if index and not printer.newPage():
            raise RuntimeError("无法创建下一张打印页")
        target = painter.viewport()
        width, height = document.page_size(number)
        scale = min(4., target.width() / width, target.height() / height,
                    4096 / max(width, height))
        pixmap = document.render_page(number, scale)
        image = QImage(pixmap.samples_mv, pixmap.width, pixmap.height, pixmap.stride,
                       QImage.Format.Format_RGB888)
        ratio = min(target.width() / width, target.height() / height)
        rect = QRectF(0, 0, width * ratio, height * ratio)
        rect.moveCenter(QRectF(target).center())
        painter.drawImage(rect, image)

    completed = False
    try:
        completed = run_steps("打印", "正在打印页面", len(pages), paint)
    finally:
        if not completed:
            printer.abort()
        finished = painter.end()
    if completed and (not finished or printer.printerState() == QPrinter.PrinterState.Error):
        raise RuntimeError("打印任务未能完成，请检查打印设置和输出位置")
    return completed


def print_document(printer, document, pages, run_steps):
    if printer.outputFormat() != QPrinter.OutputFormat.PdfFormat:
        return _paint_pages(printer, document, pages, run_steps)
    if not printer.outputFileName():
        raise ValueError("请选择打印文件的保存位置")
    target = Path(printer.outputFileName()).expanduser().absolute()
    if document.path and target.resolve() == document.path.resolve():
        raise ValueError("打印文件不能覆盖当前 PDF，请选择其他文件名")
    with TemporaryDirectory(prefix=".pdf-studio-print-", dir=target.parent) as folder:
        staged = Path(folder) / "print.pdf"
        printer.setOutputFileName(str(staged))
        try:
            if not _paint_pages(printer, document, pages, run_steps):
                return False
            os.replace(staged, target)
        finally:
            printer.setOutputFileName(str(target))
    return True
