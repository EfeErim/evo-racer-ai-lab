"""Driving episodes in worker processes changes the wall time, never a result."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest

from evo_racer.episode_pool import EpisodePool
from evo_racer.observer import RunSession, RunSettings
from evo_racer.run_library import read_run_document
from evo_racer.run_manager import RunManager
from evo_racer.tracks import PRESET_TRACKS, compile_track_payload

WAIT_SECONDS = 120.0


@pytest.fixture(scope="module")
def pool() -> Iterator[EpisodePool]:
    shared = EpisodePool(2)
    yield shared
    shared.shutdown()


def _session(track_id: str, algorithm: str, pool: EpisodePool | None) -> RunSession:
    preset = next(track for track in PRESET_TRACKS if track.track_id == track_id)
    return RunSession(
        run_id="pool-equivalence",
        compiled_track=compile_track_payload(preset.to_payload()),
        settings=RunSettings.from_payload(
            {
                "algorithm": algorithm,
                "populationSize": 10,
                "generations": 3,
                "episodeSeconds": 15,
                "seed": 211,
            }
        ),
        episode_pool=pool,
    )


def _completed_document(session: RunSession) -> str:
    for _ in range(session.settings.generations):
        session.advance()
    assert session.status == "completed"
    return json.dumps(session.to_run_document(), sort_keys=True)


@pytest.mark.parametrize(
    ("track_id", "algorithm"), [("easy-oval", "fixed-ga"), ("chicane-challenge", "neat")]
)
def test_pooled_run_equals_the_serial_run(pool: EpisodePool, track_id: str, algorithm: str) -> None:
    serial = _completed_document(_session(track_id, algorithm, None))
    pooled = _completed_document(_session(track_id, algorithm, pool))

    assert pooled == serial


def _start(manager: RunManager, algorithm: str, seed: int, generations: int = 3) -> str:
    response = manager.start(
        {
            "contractVersion": 1,
            "trackPreset": "technical-circuit",
            "track": None,
            "settings": {
                "algorithm": algorithm,
                "populationSize": 12,
                "generations": generations,
                "episodeSeconds": 15,
                "seed": seed,
            },
        }
    )
    assert response["valid"] is True
    return cast(str, cast(dict[str, Any], response["snapshot"])["runId"])


def _checkpoint(run_id: str, data_root: Path) -> dict[str, Any]:
    checkpoint = cast(dict[str, Any], read_run_document(run_id, data_root)["checkpoint"])
    snapshot = cast(dict[str, Any], checkpoint["snapshot"])
    result = cast(dict[str, Any], snapshot["result"])
    return {"generation": checkpoint["generation"], "champion": result["champion"]}


def test_two_runs_sharing_the_pool_match_serial_runs(tmp_path: Path) -> None:
    pooled = RunManager(tmp_path / "pooled", episode_workers=2)
    serial = RunManager(tmp_path / "serial")
    pooled_ids = [_start(pooled, "neat", 19), _start(pooled, "fixed-ga", 73)]
    serial_ids = [_start(serial, "neat", 19), _start(serial, "fixed-ga", 73)]
    for manager, run_ids in ((pooled, pooled_ids), (serial, serial_ids)):
        for run_id in run_ids:
            assert manager.wait_until_idle(run_id, WAIT_SECONDS)

    assert [_checkpoint(run_id, tmp_path / "pooled") for run_id in pooled_ids] == [
        _checkpoint(run_id, tmp_path / "serial") for run_id in serial_ids
    ]


def test_shutdown_cancels_queued_episodes_and_keeps_the_last_boundary(tmp_path: Path) -> None:
    manager = RunManager(tmp_path, episode_workers=2)
    run_id = _start(manager, "fixed-ga", 31, generations=1000)
    snapshot: dict[str, Any] = {}
    for _ in range(600):
        response = manager.observe({"contractVersion": 1, "runId": run_id})
        snapshot = cast(dict[str, Any], response["snapshot"])
        if snapshot["generation"] >= 1 and snapshot["generationInProgress"]:
            break
        manager.wait_until_idle(run_id, 0.05)
    assert snapshot["generation"] >= 1

    manager.shutdown()

    assert manager.wait_until_idle(run_id, WAIT_SECONDS)
    assert run_id not in manager._worker_errors
    saved = cast(dict[str, Any], read_run_document(run_id, tmp_path)["checkpoint"])
    assert 1 <= saved["generation"] < 1000
    assert saved["status"] == "running"
