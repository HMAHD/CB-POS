from pathlib import Path

WORKFLOW = Path(".github/workflows/release.yml").read_text()


def test_installer_checked_before_publication():
    assert WORKFLOW.index("test_frozen_startup.py") < WORKFLOW.index("Build Inno Setup installer")
    assert WORKFLOW.index("smoke_windows_install.ps1") < WORKFLOW.index("Upload installer artifact")


def test_rebuild_checks_source_and_public_bytes_before_manifest():
    assert 'tag_name="cbpos-1.5.0-rebuild.2"' in WORKFLOW
    assert WORKFLOW.index("tag_commit=") < WORKFLOW.index("gh release upload")
    assert (
        WORKFLOW.index("gh release upload")
        < WORKFLOW.rindex("sha256sum --check")
        < WORKFLOW.index("Generate latest.json")
    )
    assert "github.ref_type == 'tag'" in WORKFLOW
