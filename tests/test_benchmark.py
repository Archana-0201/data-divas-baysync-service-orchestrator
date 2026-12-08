"""Unit tests for the manual FCFS baseline and multi-disruption KPI benchmark."""

from pathlib import Path

from baysync.benchmark import run_benchmark_suite
from baysync.store import StateStore


def test_benchmark_suite_covers_all_four_disruption_types(tmp_path: Path) -> None:
    seed_path = Path(__file__).resolve().parent.parent / "data" / "seed_shop.json"
    state = StateStore(state_path=tmp_path / "shop_state.json", seed_path=seed_path).load()

    report = run_benchmark_suite(state)
    assert len(report.scenarios) == 4
    seen_types = {t for sc in report.scenarios for t in sc.disruption_types}
    assert seen_types == {"tech_absent", "part_delay", "walk_in", "no_show"}
    assert report.avg_cpsat_solve_ms < 5000.0
    assert report.avg_baysync_completion_pct >= report.avg_baseline_completion_pct
