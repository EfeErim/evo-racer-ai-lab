from __future__ import annotations

import pytest

from iqm_report import interquartile_mean, report_rows, stratified_bootstrap_interval


def test_interquartile_mean_cuts_a_quarter_from_each_end() -> None:
    assert interquartile_mean([100.0, 1.0, 2.0, 3.0, -50.0, 4.0, 5.0, 6.0]) == 3.5
    assert interquartile_mean([1.0, 2.0, 30.0]) == 11.0
    with pytest.raises(ValueError):
        interquartile_mean([])


def test_bootstrap_interval_is_seeded_and_contains_the_estimate() -> None:
    strata = {"a": [1.0, 2.0, 3.0, 9.0], "b": [-1.0, 4.0, 5.0]}
    first = stratified_bootstrap_interval(strata, resamples=500)
    assert first == stratified_bootstrap_interval(strata, resamples=500)
    assert first[0] <= interquartile_mean([*strata["a"], *strata["b"]]) <= first[1]


def test_report_reads_every_saved_run() -> None:
    rows = report_rows()

    assert [(row["data"], row["algorithm"], row["runs"]) for row in rows] == [
        ("development", "fixed-ga", 15),
        ("development", "neat", 15),
        ("held-out, evolving vehicle", "fixed-ga", 24),
        ("held-out, evolving vehicle", "neat", 24),
        ("held-out, frozen vehicle", "fixed-ga", 24),
        ("held-out, frozen vehicle", "neat", 24),
    ]
    # Pin one cell's values so a change to the pairing or the trimming is noticed.
    assert rows[0]["iqm"] == pytest.approx(384.4733202333333)
    assert rows[0]["wins"] == 12
