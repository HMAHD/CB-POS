"""Deterministic contracts for the Phase U performance measurement helpers."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path

from PyQt6.QtCore import QObject, QTimer, pyqtSignal
from sqlalchemy import create_engine, text

from scripts import measure_phase_u_ui as measure


class _ActivatedWidget:
    def __init__(self) -> None:
        self.activation_count = 0

    def on_activated(self) -> None:
        self.activation_count += 1


class _CompletingWorker(QObject):
    finished = pyqtSignal()

    def start(self) -> None:
        QTimer.singleShot(5, self.finished.emit)


def _clock(values: list[float]) -> Iterator[float]:
    return iter(values)


def test_duration_summary_uses_median_and_nearest_rank_p95() -> None:
    summary = measure.summarize_durations([float(value) for value in range(1, 21)])

    assert summary.sample_count == 20
    assert summary.median_ms == 10.5
    assert summary.p95_ms == 19.0
    assert summary.minimum_ms == 1.0
    assert summary.maximum_ms == 20.0


def test_construction_and_activation_measure_each_requested_repetition() -> None:
    construction_clock = _clock([0.000, 0.001, 0.010, 0.013])
    created: list[object] = []

    construction = measure.measure_construction(
        lambda: created.append(object()) or created[-1],
        repetitions=2,
        clock=lambda: next(construction_clock),
    )

    widget = _ActivatedWidget()
    activation_clock = _clock([0.000, 0.002, 0.010, 0.014])
    activation = measure.measure_activation(
        widget,
        repetitions=2,
        clock=lambda: next(activation_clock),
    )

    assert len(created) == 2
    assert construction.samples_ms == (1.0, 3.0)
    assert widget.activation_count == 2
    assert activation.samples_ms == (2.0, 4.0)


def test_query_counter_counts_statements_only_inside_context() -> None:
    engine = create_engine("sqlite:///:memory:")

    with measure.count_queries(engine) as counter:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
            connection.execute(text("SELECT 2"))

    with engine.connect() as connection:
        connection.execute(text("SELECT 3"))

    assert counter.count == 2


def test_event_loop_measurement_detects_deliberately_blocking_action(qapp) -> None:
    result = measure.measure_event_loop(lambda: time.sleep(0.04), heartbeat_ms=5)

    assert result.action_ms >= 35
    assert result.maximum_gap_ms >= 35
    assert result.heartbeat_count >= 2


def test_worker_measurement_tracks_completion_and_lifetime(qapp) -> None:
    result = measure.measure_worker(_CompletingWorker(), timeout_ms=200)

    assert result.completed is True
    assert result.timed_out is False
    assert result.lifetime_ms >= 0


def test_baseline_serialization_is_stable_and_writes_identical_json(tmp_path: Path) -> None:
    payload = {
        "rows": [{"name": "construction/login", "p95_ms": 2.5, "median_ms": 2.0}],
        "environment": {"python": "3.x", "db_mode": "sqlite"},
        "baseline_sha": "69fd64a",
    }
    expected = measure.serialize_baseline(payload)
    target = tmp_path / "baseline.json"

    measure.write_baseline(target, payload)

    assert target.read_text(encoding="utf-8") == expected
    assert json.loads(expected) == payload
    assert expected.endswith("\n")
    assert expected == measure.serialize_baseline(payload)
