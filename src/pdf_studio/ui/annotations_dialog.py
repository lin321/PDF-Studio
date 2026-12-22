"""Filter and select PDF annotations for navigation or batch removal."""

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QPushButton, QVBoxLayout,
)

from pdf_studio.ui.page_replacement import PAGE_DIALOG_STYLE


class AnnotationsDialog(QDialog):
    def __init__(self, entries, parent=None):
        super().__init__(parent)
        self.setWindowTitle("批注管理")
        self.resize(780, 500)
        self.setStyleSheet(PAGE_DIALOG_STYLE + """
            QListWidget { border:1px solid #d8dee8; border-radius:6px; background:white; color:#252b35; }
            QListWidget::item { padding:9px; }
            QListWidget::item:selected { background:#fbe6ed; color:#8f1647; }
        """)
        self.entries = list(entries)
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)

        filters = QHBoxLayout()
        filters.addWidget(QLabel("页面："))
        self.page_filter = QComboBox()
        filters.addWidget(self.page_filter)
        filters.addWidget(QLabel("类型："))
        self.type_filter = QComboBox()
        filters.addWidget(self.type_filter)
        filters.addWidget(QLabel("作者："))
        self.author_filter = QComboBox()
        self.author_filter.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.author_filter.setMinimumContentsLength(8)
        self.author_filter.setMinimumWidth(150)
        self.author_filter.setToolTip("按作者筛选；长作者名可在下拉项上悬停查看")
        filters.addWidget(self.author_filter, 1)
        self.text_filter = QLineEdit()
        self.text_filter.setClearButtonEnabled(True)
        self.text_filter.setPlaceholderText("搜索批注内容或作者…")
        filters.addWidget(self.text_filter, 2)
        root.addLayout(filters)

        self.status = QLabel()
        self.status.setObjectName("dialogHint")
        root.addWidget(self.status)
        self.listing = QListWidget()
        self.listing.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        root.addWidget(self.listing, 1)

        buttons = QHBoxLayout()
        self.go_to = QPushButton("定位到批注")
        self.go_to.setObjectName("primary")
        self.select_visible = QPushButton("选择筛选结果")
        self.remove = QPushButton("删除所选批注")
        self.properties = QPushButton("批注属性…")
        close = QPushButton("关闭")
        buttons.addWidget(self.go_to)
        buttons.addWidget(self.select_visible)
        buttons.addWidget(self.remove)
        buttons.addWidget(self.properties)
        buttons.addStretch(1)
        buttons.addWidget(close)
        root.addLayout(buttons)

        self.page_filter.currentIndexChanged.connect(self._refresh_list)
        self.type_filter.currentIndexChanged.connect(self._refresh_list)
        self.author_filter.currentIndexChanged.connect(self._refresh_list)
        self.text_filter.textChanged.connect(self._refresh_list)
        self.listing.itemSelectionChanged.connect(self._update_buttons)
        self.listing.currentItemChanged.connect(lambda *_args: self._update_buttons())
        self.listing.itemDoubleClicked.connect(lambda *_args: self.go_to.click())
        self.select_visible.clicked.connect(self._select_visible)
        close.clicked.connect(self.reject)
        self._populate_filters()
        self._refresh_list()

    @staticmethod
    def _set_options(combo, title, values):
        current = combo.currentData()
        with QSignalBlocker(combo):
            combo.clear()
            combo.addItem(title, None)
            for value, label in values:
                combo.addItem(label, value)
                combo.setItemData(combo.count() - 1, label, Qt.ItemDataRole.ToolTipRole)
                if value == current:
                    combo.setCurrentIndex(combo.count() - 1)

    def _populate_filters(self):
        pages = sorted({int(entry["page"]) for entry in self.entries})
        kinds = {entry.get("filter_kind", entry["kind"]): entry.get("type_label") or entry["kind"]
                 for entry in self.entries}
        authors = sorted({entry.get("author") or "" for entry in self.entries}, key=str.casefold)
        self._set_options(self.page_filter, "全部页面", ((page, f"第 {page + 1} 页") for page in pages))
        self._set_options(self.type_filter, "全部类型", sorted(kinds.items(), key=lambda pair: pair[1]))
        self._set_options(self.author_filter, "全部作者", ((author, author or "未署名") for author in authors))
        longest_author = max((author or "未署名" for author in authors),
                             key=self.author_filter.fontMetrics().horizontalAdvance,
                             default="未署名")
        popup_width = min(520, max(240,
                                   self.author_filter.fontMetrics().horizontalAdvance(longest_author) + 36))
        self.author_filter.view().setMinimumWidth(popup_width)
        self.author_filter.view().setMaximumWidth(520)
        self.author_filter.view().setTextElideMode(Qt.TextElideMode.ElideMiddle)

    def set_entries(self, entries):
        self.entries = list(entries)
        self._populate_filters()
        self._refresh_list()

    def filtered_entries(self):
        page = self.page_filter.currentData()
        kind = self.type_filter.currentData()
        author = self.author_filter.currentData()
        query = self.text_filter.text().strip().casefold()
        return [entry for entry in self.entries
                if (page is None or int(entry["page"]) == page)
                and (kind is None or entry.get("filter_kind", entry["kind"]) == kind)
                and (author is None or (entry.get("author") or "") == author)
                and (not query or query in str(entry.get("label", "")).casefold()
                     or query in (entry.get("author") or "").casefold()
                     or query in str(entry.get("content", "")).casefold())]

    def _refresh_list(self, *_args):
        self.listing.clear()
        entries = self.filtered_entries()
        for entry in entries:
            label = entry.get("label", "批注")
            item = QListWidgetItem(label)
            item.setToolTip(label)
            item.setData(Qt.ItemDataRole.UserRole, entry)
            self.listing.addItem(item)
        self._update_buttons()

    def _select_visible(self):
        self.listing.selectAll()

    def _update_buttons(self, *_args):
        count = len(self.listing.selectedItems())
        self.status.setText(f"显示 {self.listing.count()} / {len(self.entries)} 条批注    已选 {count} 条")
        self.go_to.setEnabled(count == 1)
        self.remove.setEnabled(count > 0)
        self.properties.setEnabled(count == 1)
        self.select_visible.setEnabled(self.listing.count() > 0)

    def current_entry(self):
        selected = self.selected_entries()
        return selected[0] if len(selected) == 1 else None

    def selected_entries(self):
        return [item.data(Qt.ItemDataRole.UserRole)
                for item in self.listing.selectedItems()]
