import os.path
from PySide6.QtWidgets import QMainWindow, QMessageBox
from PySide6.QtUiTools import QUiLoader
from app.config.config import PROJECT_ROOT_PATH


class MainWindowGUI(QMainWindow):
    def __init__(self) -> None:
        self.ui_path = os.path.join(PROJECT_ROOT_PATH, 'app/ui/main.ui')
        self.ui = QUiLoader.load(self.ui_path)

        self.ui.chat_btn.clicked.connect(self.handle_message)


    def handle_message(self) -> None:
        question = self.ui.chat_input.toPlainText()
        if question == '':
            QMessageBox.about(self.ui, '错误提示', '请输入您的问题')
