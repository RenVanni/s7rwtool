"""One offscreen QApplication for the whole test run.

Widgets need a QApplication, and only one Qt application object may exist per
process, so every Qt test uses this fixture instead of creating its own.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtCore import QCoreApplication, QSettings
    from PySide6.QtWidgets import QApplication

    QCoreApplication.setOrganizationName("s7rwtool-test")
    QCoreApplication.setApplicationName("s7rwtool-test")
    app = QApplication.instance() or QApplication([])
    QSettings().clear()
    yield app
    QSettings().clear()
