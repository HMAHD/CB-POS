"""Regression tests for AU14 U08 — Incomplete print failure reporting in ESCPOSDriver/PrintWorker."""

from unittest.mock import patch

import escpos.printer
import pytest

from cbpos.infrastructure.hardware.escpos_driver import ESCPOSDriver, PrintWorker

pytestmark = pytest.mark.usefixtures("qapp")


def _make_worker_with_driver():
    dummy = escpos.printer.Dummy()
    driver = ESCPOSDriver()
    driver.printer = dummy
    driver.connect = lambda: True
    driver.disconnect = lambda: None
    return PrintWorker(printer=driver), driver, dummy


def test_u08_raster_text_error_returns_failure_result(qtbot):
    """If rasterizing a Sinhala/Tamil line raises, print_commands returns False and PrintWorker fails the job."""
    worker, driver, _dummy = _make_worker_with_driver()
    job_results = []
    errors = []
    completed = []

    worker.job_result.connect(lambda jid, ok, msg: job_results.append((jid, ok, msg)))
    worker.error_occurred.connect(lambda msg: errors.append(msg))
    worker.job_completed.connect(lambda: completed.append(True))

    try:
        commands = [
            {"type": "text", "val": "Header"},
            {"type": "text", "val": "ලංකා තේ"},
            {"type": "cut", "partial": True},
        ]
        with patch(
            "cbpos.infrastructure.hardware.escpos_driver.render_text_line",
            side_effect=RuntimeError("font missing"),
        ):
            job_id = worker.add_job("print_receipt", commands)
            qtbot.waitUntil(lambda: len(job_results) == 1, timeout=5000)

        jid, ok, msg = job_results[0]
        assert jid == job_id
        assert ok is False
        assert msg
        assert len(errors) == 1
        assert len(completed) == 0
        assert driver.last_command_errors
    finally:
        worker.stop()
        worker.wait(5000)


def test_u08_image_error_returns_failure_result(qtbot):
    """If an image command fails to load/dither, print_commands returns False and PrintWorker fails the job."""
    worker, driver, _dummy = _make_worker_with_driver()
    job_results = []
    errors = []
    completed = []

    worker.job_result.connect(lambda jid, ok, msg: job_results.append((jid, ok, msg)))
    worker.error_occurred.connect(lambda msg: errors.append(msg))
    worker.job_completed.connect(lambda: completed.append(True))

    try:
        commands = [
            {"type": "image", "path": "/nonexistent/logo_u08.png"},
            {"type": "text", "val": "Total 100.00"},
            {"type": "cut", "partial": True},
        ]
        job_id = worker.add_job("print_receipt", commands)
        qtbot.waitUntil(lambda: len(job_results) == 1, timeout=5000)

        jid, ok, msg = job_results[0]
        assert jid == job_id
        assert ok is False
        assert msg
        assert len(errors) == 1
        assert len(completed) == 0
        assert any(ctype == "image" for ctype, _ in driver.last_command_errors)
    finally:
        worker.stop()
        worker.wait(5000)


def test_u08_plain_text_error_not_reported_as_completed(qtbot, monkeypatch):
    """If printing a plain text line fails inside PrintWorker, it emits failure and never job_completed."""
    worker, driver, dummy = _make_worker_with_driver()
    job_results = []
    completed = []

    worker.job_result.connect(lambda jid, ok, msg: job_results.append((jid, ok, msg)))
    worker.job_completed.connect(lambda: completed.append(True))

    orig_text = dummy.text

    def flaky_text(val):
        if "FAIL_LINE" in val:
            raise RuntimeError("line render exploded")
        return orig_text(val)

    monkeypatch.setattr(dummy, "text", flaky_text)

    try:
        commands = [
            {"type": "text", "val": "FAIL_LINE"},
            {"type": "cut", "partial": True},
        ]
        job_id = worker.add_job("print_receipt", commands)
        qtbot.waitUntil(lambda: len(job_results) == 1, timeout=5000)

        jid, ok, msg = job_results[0]
        assert jid == job_id
        assert ok is False
        assert msg
        assert len(completed) == 0
        assert len(driver.last_command_errors) == 1
    finally:
        worker.stop()
        worker.wait(5000)


def test_u08_clean_receipt_returns_true_and_completes(qtbot):
    """When all commands succeed, print_commands returns True and PrintWorker emits job_completed."""
    worker, driver, _dummy = _make_worker_with_driver()
    job_results = []
    completed = []

    worker.job_result.connect(lambda jid, ok, msg: job_results.append((jid, ok, msg)))
    worker.job_completed.connect(lambda: completed.append(True))

    try:
        commands = [
            {"type": "text", "val": "Hello Shop"},
            {"type": "feed", "lines": 1},
            {"type": "cut", "partial": True},
        ]
        assert driver.print_commands(commands) is True
        assert driver.last_command_errors == []

        job_id = worker.add_job("print_receipt", commands)
        qtbot.waitUntil(lambda: len(job_results) == 1, timeout=5000)

        assert job_results == [(job_id, True, "")]
        assert len(completed) == 1
    finally:
        worker.stop()
        worker.wait(5000)
