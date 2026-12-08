from pathlib import Path
import sys
from PySide6.QtWidgets import QApplication
from kify.gui.main_window import MainWindow


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    root = Path(__file__).parent
    win = MainWindow(root / "datasheets", root / "kify_settings.json")
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
