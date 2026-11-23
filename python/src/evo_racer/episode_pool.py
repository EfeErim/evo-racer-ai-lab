"""Drive a generation's episodes in worker processes.

An episode is a pure function of its track, controller, vehicle setup and duration: it
draws no random numbers and reads no shared state. A worker therefore returns the same
``EpisodeResult``, bit for bit, as the training thread would, and the caller consumes the
results in population order, so the worker count changes only the wall time.
"""

from __future__ import annotations

import os
from concurrent.futures import Future, ProcessPoolExecutor
from threading import Lock
from typing import Final

from evo_racer.simulation import (
    Controller,
    EpisodeResult,
    TrackGeometry,
    VehicleSetup,
    evaluate_episode,
)

MAX_EPISODE_WORKERS: Final = 8
_WORKER_GEOMETRY_LIMIT: Final = 4

# Per worker process: geometry built once per track instead of once per episode.
_worker_geometries: dict[str, TrackGeometry] = {}


def default_episode_workers() -> int:
    """Leave one logical core for the UI and server, and cap the pool's memory."""
    return min(MAX_EPISODE_WORKERS, (os.cpu_count() or 1) - 1)


class EpisodePool:
    """A process pool, started on first use and shared by every run of the app."""

    def __init__(self, workers: int) -> None:
        if workers < 2:
            raise ValueError("An episode pool needs at least two workers.")
        self._workers = workers
        self._executor: ProcessPoolExecutor | None = None
        self._lock = Lock()

    def submit(
        self,
        track_key: str,
        compiled_track: dict[str, object],
        controller: Controller,
        setup: VehicleSetup,
        *,
        max_seconds: float,
        selected_car_id: str,
        trace_interval_steps: int,
    ) -> Future[EpisodeResult]:
        with self._lock:
            if self._executor is None:
                self._executor = ProcessPoolExecutor(max_workers=self._workers)
            executor = self._executor
        return executor.submit(
            _drive,
            track_key,
            compiled_track,
            controller,
            setup,
            max_seconds,
            selected_car_id,
            trace_interval_steps,
        )

    def shutdown(self) -> None:
        """Cancel queued episodes; at most one running episode per worker still finishes."""
        with self._lock:
            executor, self._executor = self._executor, None
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)


def _drive(
    track_key: str,
    compiled_track: dict[str, object],
    controller: Controller,
    setup: VehicleSetup,
    max_seconds: float,
    selected_car_id: str,
    trace_interval_steps: int,
) -> EpisodeResult:
    geometry = _worker_geometries.get(track_key)
    if geometry is None:
        if len(_worker_geometries) >= _WORKER_GEOMETRY_LIMIT:
            _worker_geometries.clear()
        geometry = TrackGeometry.from_compiled(compiled_track)
        _worker_geometries[track_key] = geometry
    return evaluate_episode(
        geometry,
        controller,
        setup,
        max_seconds=max_seconds,
        selected_car_id=selected_car_id,
        trace_interval_steps=trace_interval_steps,
    )
