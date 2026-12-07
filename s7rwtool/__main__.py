import sys

from PySide6.QtWidgets import QApplication

from s7rwtool.main_window import MainWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setOrganizationName("s7rwtool")
    app.setApplicationName("S7 R/W Tool")
    app.setStyle("Fusion")
    w = MainWindow()
    w.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
