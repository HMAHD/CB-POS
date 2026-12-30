from pathlib import Path

WORKFLOW = Path(".github/workflows/release.yml").read_text()


def test_installer_checked_before_publication():
    assert WORKFLOW.index("test_frozen_startup.py") < WORKFLOW.index("Build Inno Setup installer")
    assert WORKFLOW.index("smoke_windows_install.ps1") < WORKFLOW.index("Upload installer artifact")
    install = Path("scripts/smoke_windows_install.ps1").read_text()
    assert "scripts.smoke_windows_upgrades" in install
    assert "scripts.smoke_windows_ui" in install


def test_release_checks_status_source_and_public_bytes_before_manifest():
    assert "rebuild.2" not in WORKFLOW
    assert "github.ref_type == 'tag'" in WORKFLOW
    assert WORKFLOW.index("codecov/patch") < WORKFLOW.index("gh release create")
    assert WORKFLOW.index("tag_commit=") < WORKFLOW.index("gh release create")
    assert (
        WORKFLOW.index("gh release create")
        < WORKFLOW.rindex("sha256sum --check")
        < WORKFLOW.index("Generate latest.json")
    )
