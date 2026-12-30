"""Measure the shared navigation under both production themes."""

import pytest
from PyQt6.QtWidgets import QApplication, QScrollArea

from cbpos.ui.widgets.collapsible_sidebar import CollapsibleSidebar
from tests.helpers.qss import rendered_qss

pytestmark = pytest.mark.usefixtures("qapp")


class _FakeConfigStore:
    def __init__(self, initial: dict):
        self._data = dict(initial)

    def get(self, key):
        return self._data.get(key)

    def set(self, key, value):
        self._data[key] = value


@pytest.fixture
def config_store(monkeypatch):
    import cbpos.ui.widgets.collapsible_sidebar as module

    store = _FakeConfigStore({"sidebar_collapsed": False})
    monkeypatch.setattr(module.ConfigService, "get", store.get)
    monkeypatch.setattr(module.ConfigService, "set", store.set)
    return store


def _build(collapsed: bool = False, section: bool = True) -> CollapsibleSidebar:
    sidebar = CollapsibleSidebar()
    for i in range(4):
        sidebar.add_nav_button(f"Item {i}", "fa5s.store", i)
    if section:
        sidebar.add_section_label("Management")
    for i in range(4, 11):
        sidebar.add_nav_button(f"Item {i}", "fa5s.store", i)
    sidebar.finalize()
    if collapsed:
        sidebar.set_collapsed(True)
        sidebar._anim_min.stop()
        sidebar._anim_max.stop()
        sidebar.setFixedWidth(70)
    return sidebar


@pytest.fixture
def sidebars():
    made = []
    yield made
    for s in made:
        s.close()
        s.deleteLater()


def _show_at_height(sidebar: CollapsibleSidebar, height: int) -> None:
    sidebar.resize(sidebar.width(), height)
    sidebar.show()
    QApplication.processEvents()
    QApplication.processEvents()
    assert sidebar.height() == height


def _fully_inside(parent, child) -> bool:
    top_left = child.mapTo(parent, child.rect().topLeft())
    bottom_right = child.mapTo(parent, child.rect().bottomRight())
    return parent.rect().contains(top_left) and parent.rect().contains(bottom_right)


def test_pos_and_logout_removed_from_sidebar(config_store, sidebars):
    """POS and Logout buttons were moved to the persistent top headers, freeing sidebar space."""
    sidebar = _build()
    sidebars.append(sidebar)
    assert not hasattr(sidebar, "btn_pos")
    assert not hasattr(sidebar, "btn_logout")
    assert not hasattr(sidebar, "_bottom_widget")


@pytest.mark.parametrize("collapsed", [False, True])
def test_every_nav_button_is_reachable_by_scrolling(config_store, sidebars, collapsed):
    sidebar = _build(collapsed)
    sidebars.append(sidebar)
    _show_at_height(sidebar, 450)

    scroll = sidebar.nav_scroll
    assert isinstance(scroll, QScrollArea)
    assert scroll.verticalScrollBar().maximum() > 0
    for btn in sidebar.nav_buttons:
        assert scroll.widget().isAncestorOf(btn)
        scroll.ensureWidgetVisible(btn)
        QApplication.processEvents()
        assert _fully_inside(scroll.viewport(), btn)


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("section", [False, True])
def test_navigation_fits_available_height(config_store, sidebars, theme, section):
    sidebar = _build(section=section)
    sidebars.append(sidebar)
    sidebar.setStyleSheet(rendered_qss(theme))
    scroll = sidebar.nav_scroll
    rows = {}
    for height in (450, 700, 728, 799, 800, 1040):
        _show_at_height(sidebar, height)
        sidebar.highlight(0)
        QApplication.processEvents()
        (rows[height],) = {button.height() for button in sidebar.nav_buttons}
        if height == 450:
            assert rows[height] == 40
            assert scroll.verticalScrollBar().maximum() > 0
            for button in sidebar.nav_buttons:
                scroll.ensureWidgetVisible(button)
                assert _fully_inside(scroll.viewport(), button)
        else:
            assert 48 <= rows[height] <= 50
            assert scroll.verticalScrollBar().maximum() == 0
            assert all(_fully_inside(scroll.viewport(), button) for button in sidebar.nav_buttons)
    assert abs(rows[799] - rows[800]) <= 1
    assert rows[1040] == 50
    assert sidebar.nav_layout.spacing() == 8
