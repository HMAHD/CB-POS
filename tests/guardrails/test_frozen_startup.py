"""Exercise source discovery and the actual PyInstaller archive in release CI."""

import dis
import os
import subprocess
import sys

import pytest

import main


def test_splash_stages_visible_to_pyinstaller():
    imports = {i.argval for i in dis.get_instructions(main._load_main_window_class) if i.opname == "IMPORT_NAME"}
    assert {module for _, module in main._MAIN_WINDOW_IMPORT_STAGES} <= imports


@pytest.mark.skipif(not os.getenv("CBPOS_EXE"), reason="requires built executable")
def test_frozen_startup_modules():
    listing = subprocess.check_output(
        [sys.executable, "-m", "PyInstaller.utils.cliutils.archive_viewer", "-r", "-b", os.environ["CBPOS_EXE"]],
        text=True,
    )
    required = {module for _, module in main._MAIN_WINDOW_IMPORT_STAGES}
    required.add("scripts.seed")
    required.update(f"cbpos.ui.views.{view}_view" for view in ("login", "sales", "management", "settings"))
    assert required <= set(listing.split())
