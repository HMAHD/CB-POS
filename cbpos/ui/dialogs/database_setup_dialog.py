import logging

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from cbpos.core.services.theme_service import ThemeService
from cbpos.i18n import _t
from cbpos.ui.resources.icons import Icons
from cbpos.ui.styles.tokens import THEME_TOKENS

logger = logging.getLogger(__name__)


class DatabaseSetupDialog(QDialog):
    """First-run dialog to choose between empty or demo database."""

    CHOICE_EMPTY = "empty"
    CHOICE_DEMO = "demo"

    def __init__(self, parent=None):
        """Initialize the dialog with the empty-database and demo-database option cards."""
        super().__init__(parent)
        self.setWindowTitle(_t("db_setup.title"))
        self.setMinimumSize(600, 420)
        self.resize(640, 440)
        self.setObjectName("DatabaseSetupDialog")
        self.choice = None
        self._init_ui()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(30, 25, 30, 25)
        layout.setSpacing(15)

        # Title
        lbl_title = QLabel(_t("db_setup.heading"))
        lbl_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_title.setObjectName("WizardTitle")
        layout.addWidget(lbl_title)

        # Description
        lbl_desc = QLabel(_t("db_setup.description"))
        lbl_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_desc.setWordWrap(True)
        lbl_desc.setProperty("class", "muted")
        layout.addWidget(lbl_desc)

        layout.addSpacing(10)

        # Two equal-width option cards side by side
        cards_layout = QGridLayout()
        cards_layout.setHorizontalSpacing(15)
        cards_layout.setVerticalSpacing(0)

        tokens = THEME_TOKENS.get(ThemeService.current_theme, THEME_TOKENS["Dark"])

        # --- Empty Database Card ---
        self.empty_card = QFrame()
        self.empty_card.setObjectName("SetupCard")
        empty_layout = QVBoxLayout(self.empty_card)
        empty_layout.setContentsMargins(20, 22, 20, 20)
        empty_layout.setSpacing(10)

        self.lbl_empty_icon = QLabel()
        self.lbl_empty_icon.setObjectName("SetupCardIcon")
        self.lbl_empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_empty_icon.setPixmap(Icons.get(Icons.STORE, tokens["ACCENT"]).pixmap(QSize(40, 40), 2.0))
        empty_layout.addWidget(self.lbl_empty_icon, alignment=Qt.AlignmentFlag.AlignHCenter)

        lbl_empty_title = QLabel(_t("db_setup.empty_title"))
        lbl_empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_empty_title.setProperty("class", "bold")
        empty_layout.addWidget(lbl_empty_title)

        lbl_empty_desc = QLabel(_t("db_setup.empty_desc"))
        lbl_empty_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_empty_desc.setWordWrap(True)
        lbl_empty_desc.setProperty("class", "muted")
        empty_layout.addWidget(lbl_empty_desc)

        empty_layout.addStretch()

        self.btn_empty = QPushButton(_t("db_setup.btn_empty"))
        self.btn_empty.setObjectName("BtnStartFresh")
        self.btn_empty.setProperty("class", "primary")
        self.btn_empty.setMinimumHeight(40)
        self.btn_empty.setDefault(True)
        self.btn_empty.setAutoDefault(True)
        self.btn_empty.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_empty.clicked.connect(self._choose_empty)
        empty_layout.addWidget(self.btn_empty)

        cards_layout.addWidget(self.empty_card, 0, 0)

        # --- Demo Database Card ---
        self.demo_card = QFrame()
        self.demo_card.setObjectName("SetupCard")
        demo_layout = QVBoxLayout(self.demo_card)
        demo_layout.setContentsMargins(20, 22, 20, 20)
        demo_layout.setSpacing(10)

        self.lbl_demo_icon = QLabel()
        self.lbl_demo_icon.setObjectName("SetupCardIcon")
        self.lbl_demo_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_demo_icon.setPixmap(Icons.get(Icons.INVENTORY, tokens["TEXT_SECONDARY"]).pixmap(QSize(40, 40), 2.0))
        demo_layout.addWidget(self.lbl_demo_icon, alignment=Qt.AlignmentFlag.AlignHCenter)

        lbl_demo_title = QLabel(_t("db_setup.demo_title"))
        lbl_demo_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_demo_title.setProperty("class", "bold")
        demo_layout.addWidget(lbl_demo_title)

        lbl_demo_desc = QLabel(_t("db_setup.demo_desc"))
        lbl_demo_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_demo_desc.setWordWrap(True)
        lbl_demo_desc.setProperty("class", "muted")
        demo_layout.addWidget(lbl_demo_desc)

        demo_layout.addStretch()

        self.btn_demo = QPushButton(_t("db_setup.btn_demo"))
        self.btn_demo.setObjectName("BtnLoadDemo")
        self.btn_demo.setProperty("class", "secondary")
        self.btn_demo.setMinimumHeight(40)
        self.btn_demo.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_demo.clicked.connect(self._choose_demo)
        demo_layout.addWidget(self.btn_demo)

        cards_layout.addWidget(self.demo_card, 0, 1)

        equal_card_w = max(self.empty_card.sizeHint().width(), self.demo_card.sizeHint().width())
        cards_layout.setColumnStretch(0, 1)
        cards_layout.setColumnStretch(1, 1)
        cards_layout.setColumnMinimumWidth(0, equal_card_w)
        cards_layout.setColumnMinimumWidth(1, equal_card_w)

        layout.addLayout(cards_layout)
        layout.addStretch()

        self.setTabOrder(self.btn_empty, self.btn_demo)

        hint = self.sizeHint()
        min_w = max(600, min(hint.width(), 820))
        min_h = max(420, min(hint.height(), 600))
        self.setMinimumSize(min_w, min_h)
        self.resize(max(660, min_w), max(440, min_h))

    def _choose_empty(self) -> None:
        """User chose Start Fresh."""
        self.choice = self.CHOICE_EMPTY
        self.accept()

    def _choose_demo(self) -> None:
        """User chose Demo Data."""
        self.choice = self.CHOICE_DEMO
        self.accept()
