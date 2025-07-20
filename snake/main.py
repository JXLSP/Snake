import sys
from PySide6.QtWidgets import QApplication
from app.core.windows import MainWindowGUI


def main() -> None:
    app = QApplication(sys.argv)
    ui = MainWindowGUI()
    ui.show()
    sys.exit(app.exec())


if __name__ == '__main__':
    main()
