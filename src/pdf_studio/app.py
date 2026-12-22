import sys

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import QApplication

from pdf_studio.ui.main_window import MainWindow
from pdf_studio.ui.icons import application_icon
from pdf_studio.ui.localization import install_chinese_ui


def set_application_icon(app):
    app.setWindowIcon(application_icon())


def main() -> int:
    QCoreApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs, True)
    app = QApplication(sys.argv)
    # Stable application name keeps existing local recovery storage reachable.
    # The user-visible display name is set in install_chinese_ui().
    app.setApplicationName("PDF Studio")
    app.setOrganizationName("PDF Studio")
    set_application_icon(app)
    install_chinese_ui(app)
    window = MainWindow()
    window.show()
    return app.exec()

