"""Local, offline speech using the operating system speech engine."""
import re
import shutil
import subprocess
import sys

from PySide6.QtCore import QObject, QProcess, Signal
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFormLayout,
                               QLabel, QLineEdit, QSpinBox)

from pdf_studio.core.document import parse_pages
from pdf_studio.ui.localization import localize_standard_buttons


def local_voices():
    if sys.platform != "darwin" or not shutil.which("say"):
        return [("系统默认", "")]
    try:
        result = subprocess.run(["/usr/bin/say", "-v", "?"], check=False,
                                capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return [("系统默认", "")]
    voices = []
    for line in (result.stdout + "\n" + result.stderr).splitlines():
        match = re.match(r"^(.+?)\s{2,}([a-z]{2}_[A-Z]{2})\s+#", line)
        if match:
            name, locale = match.groups()
            voices.append((f"{name} · {locale}", name))
    return [("系统默认", "")] + voices


class SpeechDialog(QDialog):
    def __init__(self, page_count, current_page, has_selection=False, parent=None):
        super().__init__(parent)
        self.setWindowTitle("本地朗读")
        self.resize(460, 260)
        form = QFormLayout(self)
        self.scope = QComboBox()
        if has_selection:
            self.scope.addItem("朗读当前选中文字", "selection")
        self.scope.addItem("朗读当前页", "current")
        self.scope.addItem("从当前页读到文档末尾", "remaining")
        self.scope.addItem("指定页码范围", "range")
        form.addRow("范围", self.scope)
        self.page_range = QLineEdit(f"{current_page + 1}-{page_count}")
        form.addRow("页码", self.page_range)
        self.scope.currentIndexChanged.connect(
            lambda: self.page_range.setEnabled(self.scope.currentData() == "range"))
        self.voice = QComboBox()
        for label, value in local_voices():
            self.voice.addItem(label, value)
        preferred = next((i for i in range(self.voice.count())
                          if "zh_CN" in self.voice.itemText(i)), -1)
        if preferred >= 0:
            self.voice.setCurrentIndex(preferred)
        form.addRow("系统语音", self.voice)
        self.rate = QSpinBox()
        self.rate.setRange(80, 300)
        self.rate.setValue(180)
        self.rate.setSuffix(" 词/分钟")
        form.addRow("语速", self.rate)
        note = QLabel("使用本机系统语音，不上传文档。音色取决于系统已安装的语音包。")
        note.setWordWrap(True)
        form.addRow(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        localize_standard_buttons(buttons)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self.page_range.setEnabled(False)
        self.page_count = int(page_count)
        self.current_page = int(current_page)

    def selection(self):
        scope = self.scope.currentData()
        if scope == "range":
            pages = parse_pages(self.page_range.text(), self.page_count)
        elif scope == "remaining":
            pages = list(range(self.current_page, self.page_count))
        elif scope == "current":
            pages = [self.current_page]
        else:
            pages = []
        return {"scope": scope, "pages": pages,
                "voice": self.voice.currentData(), "rate": self.rate.value()}


class LocalSpeechPlayer(QObject):
    """One-page-at-a-time QProcess wrapper with no shell or network service."""
    finished = Signal()
    failed = Signal(str)

    def __init__(self, voice="", rate=180, parent=None):
        super().__init__(parent)
        self.voice = str(voice or "")
        self.rate = max(80, min(300, int(rate)))
        self.process = QProcess(self)
        self.process.finished.connect(self._finished)
        self.process.errorOccurred.connect(self._error)
        self._pending = False

    @staticmethod
    def command(text, voice="", rate=180, platform=None):
        platform = platform or sys.platform
        rate = max(80, min(300, int(rate)))
        text = str(text).strip()
        if not text:
            raise ValueError("当前页面没有可朗读的文字")
        if platform == "darwin":
            args = ["-r", str(rate)]
            if voice:
                args += ["-v", str(voice)]
            return "/usr/bin/say", args + [text]
        if platform.startswith("linux"):
            program = shutil.which("espeak-ng") or shutil.which("espeak")
            if not program:
                raise RuntimeError("未找到本机 espeak-ng 或 espeak 语音程序")
            args = ["-s", str(rate)]
            if voice:
                args += ["-v", str(voice)]
            return program, args + [text]
        raise RuntimeError("此平台暂未接入本地 PDF 朗读程序")

    def speak(self, text):
        try:
            program, arguments = self.command(text, self.voice, self.rate)
        except Exception as error:
            self.failed.emit(str(error))
            return False
        self._pending = True
        self.process.start(program, arguments)
        return True

    def stop(self):
        self._pending = False
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.process.kill()

    def _finished(self, _code, status):
        pending, self._pending = self._pending, False
        if status != QProcess.ExitStatus.NormalExit:
            self.failed.emit("本机语音程序异常退出")
        elif pending:
            self.finished.emit()

    def _error(self, error):
        if error == QProcess.ProcessError.FailedToStart and self._pending:
            self._pending = False
            self.failed.emit("无法启动本机语音程序")
