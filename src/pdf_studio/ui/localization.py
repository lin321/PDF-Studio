"""Application-owned Chinese UI, independent of the operating system language."""

import logging
import re

from PySide6.QtCore import QCoreApplication, QEvent, QLibraryInfo, QLocale, QObject, Qt, QTranslator
from PySide6.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QInputDialog, QLabel, QMenu, QMessageBox,
)

from pdf_studio.ui.dialog_controls import DIALOG_CONTROL_STYLE


APP_DISPLAY_NAME = "PDF Studio"

# Qt's shipped Chinese catalog leaves some file-dialog strings untranslated.
# This also covers the core controls if a distribution omits its .qm files.
_FALLBACK = {
    "OK": "确定", "&OK": "确定", "Cancel": "取消", "&Cancel": "取消",
    "Close": "关闭", "&Close": "关闭", "Quit": "退出", "Exit": "退出",
    "Save": "保存", "&Save": "保存", "Save All": "全部保存", "Save &All": "全部保存",
    "Save As": "另存为", "Save As...": "另存为…", "&Save As...": "另存为…",
    "Open": "打开", "&Open": "打开", "Yes": "是", "&Yes": "是",
    "No": "否", "&No": "否", "Yes to &All": "全部选是", "N&o to All": "全部选否",
    "Abort": "中止", "&Abort": "中止", "Retry": "重试", "&Retry": "重试",
    "Ignore": "忽略", "&Ignore": "忽略", "Apply": "应用", "&Apply": "应用",
    "Reset": "重置", "&Reset": "重置", "Help": "帮助", "&Help": "帮助",
    "Discard": "不保存", "&Discard": "不保存", "Don't Save": "不保存",
    "Restore Defaults": "恢复默认设置", "Restore &Defaults": "恢复默认设置",
    "Show Details...": "显示详细信息…", "Hide Details...": "隐藏详细信息…",
    "&Show Details...": "显示详细信息…", "&Hide Details...": "隐藏详细信息…",
    "Look in:": "查找位置：", "&Look in:": "查找位置：",
    "Save in:": "保存位置：", "Save &in:": "保存位置：",
    "File &name:": "文件名：", "File name:": "文件名：",
    "Files of &type:": "文件类型：", "Files of type:": "文件类型：",
    "All Files (*)": "所有文件 (*)", "All files (*)": "所有文件 (*)",
    "Choose a Color": "选择颜色", "Select Color": "选择颜色",
    "&Basic colors": "基本颜色", "&Custom colors": "自定义颜色",
    "&Add to Custom Colors": "添加到自定义颜色", "&Pick Screen Color": "拾取屏幕颜色",
    "&HTML:": "颜色代码：", "HTML:": "颜色代码：",
    "&Undo": "撤销", "&Redo": "重做", "Cu&t": "剪切", "&Copy": "复制",
    "&Paste": "粘贴", "Delete": "删除", "&Delete": "删除", "Select All": "全选",
    "Select &All": "全选", "Undo": "撤销", "Redo": "重做", "Cut": "剪切",
    "Copy": "复制", "Paste": "粘贴", "Back": "后退", "Forward": "前进",
    "Print": "打印", "&Print": "打印", "Properties": "属性", "&Properties": "属性",
    "Enter a value:": "请输入：", "Select a value:": "请选择：",
}

_BUTTON_LABELS = {
    "Ok": "确定", "Open": "打开", "Save": "保存", "SaveAll": "全部保存",
    "Cancel": "取消", "Close": "关闭", "Yes": "是", "YesToAll": "全部选是",
    "No": "否", "NoToAll": "全部选否", "Abort": "中止", "Retry": "重试",
    "Ignore": "忽略", "Apply": "应用", "Reset": "重置", "Help": "帮助",
    "Discard": "不保存", "RestoreDefaults": "恢复默认设置",
}

# A shared baseline for dialogs that do not define a bespoke visual treatment.
# It is prepended to each dialog's own QSS so more specific dialog styles and
# inline control styles keep their existing behavior.
_DIALOG_THEME = """
    QDialog { background:#ffffff; color:#252b35; }
    QLabel { color:#384253; }
    QLabel#dialogTitle { color:#202733; font-size:18px; font-weight:700; }
    QLabel#dialogHint { color:#758092; font-size:12px; }
    QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateEdit, QTimeEdit,
    QTextEdit, QPlainTextEdit {
        min-height:32px; border:1px solid #d8dee8; border-radius:6px;
        padding:3px 8px; background:#ffffff; color:#252b35;
        selection-background-color:#f5dce6; selection-color:#252b35;
    }
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus,
    QDateEdit:focus, QTimeEdit:focus, QTextEdit:focus, QPlainTextEdit:focus {
        border-color:#cf2d69;
    }
    QComboBox QAbstractItemView {
        background:#ffffff; color:#252b35; border:1px solid #d8dee8;
        selection-background-color:#fbe8ef; selection-color:#c91654; padding:4px;
    }
    QListView, QTreeView, QTableView {
        background:#ffffff; alternate-background-color:#f8f9fb;
        color:#384253; border:1px solid #e1e5ec;
        selection-background-color:#fbe8ef; selection-color:#303846;
        outline:0;
    }
    QListView::item, QTreeView::item, QTableView::item {
        min-height:26px; padding:3px 6px; border-radius:4px;
    }
    QListView::item:hover, QTreeView::item:hover, QTableView::item:hover {
        background:#f6f7f9;
    }
    QListView::item:selected, QTreeView::item:selected, QTableView::item:selected {
        background:#fbe8ef; color:#c91654;
    }
    QHeaderView::section {
        min-height:27px; padding:3px 7px; border:0;
        border-bottom:1px solid #e1e5ec; background:#f8f9fb;
        color:#697487; font-weight:600;
    }
    QFileDialog QToolButton {
        min-width:28px; min-height:28px; padding:4px; border:0;
        border-radius:5px; color:#526074;
    }
    QFileDialog QToolButton:hover { background:#fbe8ef; color:#c91654; }
    QCheckBox { spacing:8px; color:#384253; }
    QGroupBox {
        margin-top:10px; padding:14px 12px 10px; border:1px solid #e1e5ec;
        border-radius:8px; background:#ffffff; color:#303846; font-weight:600;
    }
    QGroupBox::title { subcontrol-origin:margin; left:10px; padding:0 5px; }
    QPushButton {
        min-height:34px; padding:0 14px; border:1px solid #d8dee8;
        border-radius:6px; background:#ffffff; color:#323a47;
    }
    QPushButton:hover { background:#f7f8fa; border-color:#c5ccd7; }
    QPushButton:pressed { background:#eef0f4; }
    QPushButton:disabled { background:#f3f4f6; color:#9aa1ac; border-color:#e5e7eb; }
    QPushButton#primary { background:#cf2d69; color:#ffffff; border-color:#cf2d69; font-weight:600; }
    QPushButton#primary:hover { background:#b9235b; border-color:#b9235b; }
    QPushButton#primary:disabled { background:#f1f3f5; color:#9aa1ac; border-color:#e5e7eb; }
""" + DIALOG_CONTROL_STYLE

_MENU_THEME = """
    QMenu {
        background:#ffffff; color:#303846; border:1px solid #dfe3e9;
        border-radius:9px; padding:6px; font-size:13px;
    }
    QMenu::item {
        min-height:22px; padding:7px 26px; margin:1px 3px;
        border-radius:6px;
    }
    QMenu::item:selected { background:#fbe8ef; color:#c91654; }
    QMenu::item:disabled { color:#9aa2af; }
    QMenu::item:checked { color:#c91654; font-weight:600; }
    QMenu::separator {
        height:1px; background:#e8ebf0; margin:5px 8px;
    }
"""


def _apply_dialog_theme(dialog):
    if dialog.property("_pdf_studio_dialog_theme"):
        return
    dialog.setStyleSheet(_DIALOG_THEME + "\n" + dialog.styleSheet())
    dialog.setProperty("_pdf_studio_dialog_theme", True)


def _highlight_dialog_actions(dialog):
    if isinstance(dialog, QMessageBox):
        default = dialog.defaultButton()
        if default is not None and not default.objectName():
            default.setObjectName("primary")
    for box in dialog.findChildren(QDialogButtonBox):
        for button in box.buttons():
            if button.objectName():
                continue
            role = box.buttonRole(button)
            if role in (QDialogButtonBox.ButtonRole.AcceptRole,
                        QDialogButtonBox.ButtonRole.YesRole,
                        QDialogButtonBox.ButtonRole.ApplyRole):
                button.setObjectName("primary")
                button.style().unpolish(button)
                button.style().polish(button)
                button.update()


def _align_dialog_forms(dialog):
    forms = dialog.findChildren(QFormLayout)
    labels = []
    for form in forms:
        for row in range(form.rowCount()):
            item = form.itemAt(row, QFormLayout.ItemRole.LabelRole)
            label = item.widget() if item is not None else None
            if isinstance(label, QLabel):
                labels.append(label)
    if not labels:
        return

    label_width = min(190, max(112, *(label.sizeHint().width() for label in labels)))
    for form in forms:
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        form.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        form.setHorizontalSpacing(max(12, form.horizontalSpacing()))
        form.setVerticalSpacing(max(8, form.verticalSpacing()))
        for row in range(form.rowCount()):
            item = form.itemAt(row, QFormLayout.ItemRole.LabelRole)
            label = item.widget() if item is not None else None
            if isinstance(label, QLabel):
                label.setFixedWidth(label_width)
                label.setWordWrap(True)


def _apply_menu_theme(menu):
    if menu.property("_pdf_studio_menu_theme"):
        return
    menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    menu.setStyleSheet(_MENU_THEME + "\n" + menu.styleSheet())
    menu.setProperty("_pdf_studio_menu_theme", True)


class _ChineseFallback(QTranslator):
    def translate(self, context, sourceText, disambiguation=None, n=-1):
        # None is a null QString: allow Qt to continue to its own catalog.
        # An empty string is a valid translation and breaks internal strings
        # such as custom QPageSize names used by the PDF writer.
        return _FALLBACK.get(sourceText) if context.startswith("Q") else None


def localize_standard_buttons(box):
    for name, label in _BUTTON_LABELS.items():
        standard = getattr(type(box).StandardButton, name, None)
        if standard is not None:
            button = box.button(standard)
            if button is not None:
                button.setText(label)
    return box


class _ChineseDialogFilter(QObject):
    def eventFilter(self, watched, event):
        if (event.type() in (QEvent.Type.Polish, QEvent.Type.Show)
                and isinstance(watched, QMenu)):
            _apply_menu_theme(watched)
        if event.type() == QEvent.Type.Show and isinstance(watched, QDialog):
            _highlight_dialog_actions(watched)
            _apply_dialog_theme(watched)
            _align_dialog_forms(watched)
        if event.type() in (QEvent.Type.Polish, QEvent.Type.Show):
            if isinstance(watched, (QDialogButtonBox, QMessageBox)):
                localize_standard_buttons(watched)
            elif isinstance(watched, QInputDialog):
                watched.setOkButtonText("确定")
                watched.setCancelButtonText("取消")
            elif isinstance(watched, QFileDialog):
                watched.setLabelText(QFileDialog.DialogLabel.LookIn, "查找位置：")
                watched.setLabelText(QFileDialog.DialogLabel.FileName, "文件名：")
                watched.setLabelText(QFileDialog.DialogLabel.FileType, "文件类型：")
                watched.setLabelText(QFileDialog.DialogLabel.Accept,
                                     "保存" if watched.acceptMode() == QFileDialog.AcceptMode.AcceptSave else "打开")
                watched.setLabelText(QFileDialog.DialogLabel.Reject, "取消")
        return False


def install_chinese_ui(app=None):
    app = app or QApplication.instance()
    if app is None:
        raise RuntimeError("请先创建应用程序")
    QLocale.setDefault(QLocale("zh_CN"))
    # macOS/Windows native dialogs otherwise follow the OS's English language.
    QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs, True)
    app.setApplicationDisplayName(APP_DISPLAY_NAME)
    if hasattr(app, "_chinese_ui"):
        return
    catalog = QTranslator(app)
    loaded = catalog.load("qtbase_zh_CN", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath))
    if loaded:
        app.installTranslator(catalog)
    fallback = _ChineseFallback(app)
    app.installTranslator(fallback)
    event_filter = _ChineseDialogFilter(app)
    app.installEventFilter(event_filter)
    # Keep translators and filter alive for the full QApplication lifetime.
    app._chinese_ui = (catalog, fallback, event_filter)


def describe_error(error):
    """Keep library diagnostics out of dialogs while preserving actionable Chinese."""
    logging.getLogger(__name__).debug("底层错误：%s", error, exc_info=True)
    message = str(error).strip()
    if isinstance(error, FileNotFoundError):
        return "找不到所需文件，请检查文件是否已被移动或删除。"
    if isinstance(error, PermissionError):
        return message if re.search(r"[\u4e00-\u9fff]", message) else "没有访问权限，请检查文件权限以及文档的编辑限制。"
    if isinstance(error, FileExistsError):
        return message if re.search(r"[\u4e00-\u9fff]", message) else "目标文件已经存在，请更换文件名或选择其他保存位置。"
    if isinstance(error, IsADirectoryError):
        return "所选位置是文件夹，请选择一个文件。"
    if isinstance(error, OSError) and error.errno == 28:
        return "磁盘空间不足，请清理空间后重试。"
    if re.search(r"[\u4e00-\u9fff]", message):
        return message
    lower = message.lower()
    if any(word in lower for word in ("password", "encrypted", "authenticate")):
        return "文档或证书需要正确的密码，请检查密码后重试。"
    if any(word in lower for word in ("broken", "malformed", "not a pdf", "cannot open", "empty file", "invalid pdf")):
        return "无法读取此文件，请确认文件完整、未损坏且为支持的文档格式。"
    if "font" in lower:
        return "无法使用所选字体，请更换本机已安装的字体后重试。"
    if any(word in lower for word in ("no space", "disk full")):
        return "磁盘空间不足，请清理空间后重试。"
    if any(word in lower for word in ("permission", "access denied", "read-only")):
        return "无法写入文件，请检查保存位置的权限及文件是否为只读。"
    return "操作未能完成，请检查文件是否有效以及当前操作的设置，然后重试。"
