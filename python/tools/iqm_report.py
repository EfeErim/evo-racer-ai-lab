"""Interquartile mean and stratified-bootstrap intervals of evolved-minus-control fitness.

Reads only the saved experiment data; it runs no training. With three to five seeds per
cell a win count hides how large the differences are and how much they vary, so this
reports the interquartile mean (IQM) of the paired differences with a 95% percentile
interval from a bootstrap that resamples seeds within each cell, following Agarwal et al.,
"Deep reinforcement learning at the edge of the statistical precipice" (NeurIPS 2021).
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Final, cast

DATA_DIR: Final = Path(__file__).parents[2] / "docs" / "experiments" / "data"
BOOTSTRAP_RESAMPLES: Final = 10_000
BOOTSTRAP_SEED: Final = 0

type Strata = dict[str, list[float]]


def interquartile_mean(values: Sequence[float]) -> float:
    """Mean of the values left after cutting a quarter from each end.

    Cuts ``floor(n / 4)`` values from each end, as ``scipy.stats.trim_mean(values, 0.25)``.
    """
    if not values:
        raise ValueError("The interquartile mean needs at least one value.")
    ordered = sorted(values)
    cut = len(ordered) // 4
    kept = ordered[cut : len(ordered) - cut]
    return sum(kept) / len(kept)


def stratified_bootstrap_interval(
    strata: Strata,
    *,
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
) -> tuple[float, float]:
    """95% percentile interval of the IQM, resampling with replacement inside each stratum."""
    generator = random.Random(seed)
    groups = [values for _, values in sorted(strata.items())]
    estimates = sorted(
        interquartile_mean(
            [value for group in groups for value in generator.choices(group, k=len(group))]
        )
        for _ in range(resamples)
    )
    return estimates[int(0.025 * resamples)], estimates[int(0.975 * resamples) - 1]


def development_strata(benchmark: dict[str, object], algorithm: str) -> Strata:
    """Champion minus same-budget control fitness, one stratum per track."""
    strata: Strata = {}
    for case in cast(list[dict[str, object]], benchmark["cases"]):
        if case["algorithm"] == algorithm:
            difference = cast(float, case["championFitness"]) - cast(float, case["controlFitness"])
            strata.setdefault(cast(str, case["presetId"]), []).append(difference)
    return strata


def heldout_strata(
    cells: Iterable[dict[str, object]], algorithm: str, fixed_vehicle: bool
) -> Strata:
    """Saved paired differences, one stratum per track and budget."""
    strata: Strata = {}
    for cell in cells:
        if cell["algorithm"] == algorithm and cell["fixedVehicle"] is fixed_vehicle:
            key = f"{cell['trackId']}/{cell['budget']}"
            strata.setdefault(key, []).extend(cast(list[float], cell["pairedFitnessDifferences"]))
    return strata


def report_rows(data_dir: Path = DATA_DIR) -> list[dict[str, object]]:
    """One row per data set, algorithm and vehicle mode."""
    benchmark = json.loads((data_dir / "learning-benchmark-v2.json").read_text(encoding="utf-8"))
    heldout = json.loads((data_dir / "heldout-v2-summary.json").read_text(encoding="utf-8"))
    sources: list[tuple[str, str, Strata]] = []
    for algorithm in ("fixed-ga", "neat"):
        sources.append(("development", algorithm, development_strata(benchmark, algorithm)))
    for fixed_vehicle, label in (
        (False, "held-out, evolving vehicle"),
        (True, "held-out, frozen vehicle"),
    ):
        for algorithm in ("fixed-ga", "neat"):
            sources.append((label, algorithm, heldout_strata(heldout, algorithm, fixed_vehicle)))
    rows: list[dict[str, object]] = []
    for label, algorithm, strata in sources:
        values = [value for group in strata.values() for value in group]
        low, high = stratified_bootstrap_interval(strata)
        rows.append(
            {
                "data": label,
                "algorithm": algorithm,
                "runs": len(values),
                "iqm": interquartile_mean(values),
                "interval": (low, high),
                "wins": sum(value > 0.0 for value in values),
            }
        )
    return rows


def main() -> int:
    """Print the report as a Markdown table."""
    argparse.ArgumentParser(description=__doc__).parse_args()
    print("| Data | Algorithm | Runs | IQM of evolved - control | 95% interval | Wins |")
    print("|---|---|---|---|---|---|")
    for row in report_rows():
        low, high = cast(tuple[float, float], row["interval"])
        print(
            f"| {row['data']} | {row['algorithm']} | {row['runs']} | {row['iqm']:.0f} "
            f"| [{low:.0f}, {high:.0f}] | {row['wins']} / {row['runs']} |"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
