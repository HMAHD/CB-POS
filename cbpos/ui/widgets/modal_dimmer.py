"""Dialog Table Alternating Row Colors Event Filter (Decision D55, #1079).

Historically this module also rendered a ``ModalDimmer`` backdrop scrim behind
modal dialogs, which was removed under Decision D55 (#1079) because transient
PyQt6 SIP wrappers on static C++-owned dialogs (``QMessageBox``, ``QFileDialog``)
could leave orphaned overlays over the main window.

Provides:
- ``ModalDimmerManager``: Lightweight application-level event filter ensuring
  dialog tables and trees enable alternating row colors on ``Show``.
- ``install_modal_dimmer_filter`` / ``uninstall_modal_dimmer_filter``: Lifecycle
  helpers to activate or deactivate the event filter on ``QApplication``.
"""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QObject
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QTableView,
    QTableWidget,
    QTreeView,
    QTreeWidget,
    QWidget,
)


class ModalDimmerManager(QObject):
    """Application-wide event filter enforcing alternating row colors on dialog tables and trees."""

    _instance: ModalDimmerManager | None = None

    def reset(self) -> None:
        """Reset manager state (kept as a clean lifecycle hook between tests)."""

    @classmethod
    def instance(cls) -> ModalDimmerManager:
        """Return the process-wide singleton instance of ``ModalDimmerManager``."""
        if cls._instance is None:
            cls._instance = ModalDimmerManager()
        return cls._instance

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        """Enable alternating row colors once when a ``QDialog`` is first shown."""
        if (
            isinstance(obj, QDialog)
            and event.type() == QEvent.Type.Show
            and not event.spontaneous()
            and not obj.property("_cbpos_alt_rows_applied")
        ):
            self._enable_alternating_colors(obj)
            obj.setProperty("_cbpos_alt_rows_applied", True)
        return super().eventFilter(obj, event)

    @staticmethod
    def _enable_alternating_colors(widget: QWidget) -> None:
        """Enable alternating row colors on all tables and trees inside ``widget``."""
        for view in widget.findChildren((QTableWidget, QTableView, QTreeWidget, QTreeView)):
            if not view.alternatingRowColors():
                view.setAlternatingRowColors(True)


def install_modal_dimmer_filter(app: QApplication | None = None) -> ModalDimmerManager:
    """Install the ``ModalDimmerManager`` event filter on the ``QApplication`` instance."""
    qapp = app or QApplication.instance()
    if qapp is None:
        return ModalDimmerManager.instance()

    mgr = ModalDimmerManager.instance()
    qapp.removeEventFilter(mgr)  # Prevent duplicate registration
    qapp.installEventFilter(mgr)
    return mgr


def uninstall_modal_dimmer_filter(app: QApplication | None = None) -> None:
    """Uninstall the ``ModalDimmerManager`` event filter and reset state."""
    qapp = app or QApplication.instance()
    if qapp is not None and ModalDimmerManager._instance is not None:
        qapp.removeEventFilter(ModalDimmerManager._instance)
    if ModalDimmerManager._instance is not None:
        ModalDimmerManager._instance.reset()
