"""Smoke tests for Streamlit figure builders in app.py."""

from pathlib import Path

from app import build_gantt_figure, build_ripple_figure
from baysync.models import Event
from baysync.ripple import analyze_ripple
from baysync.store import StateStore


def test_app_plotly_figures_render(tmp_path: Path) -> None:
    seed_path = Path(__file__).resolve().parent.parent / "data" / "seed_shop.json"
    state = StateStore(state_path=tmp_path / "shop_state.json", seed_path=seed_path).load()

    gantt = build_gantt_figure(state, state.active_plan, "Active Schedule")
    assert len(gantt.data) > 0

    events = [Event(event_type="tech_absent", reported_at="09:15", technician_id="Suresh")]
    graph, impacts = analyze_ripple(state, events)
    ripple_fig = build_ripple_figure(graph, {i.job_id: i.impact_type for i in impacts})
    assert len(ripple_fig.data) == 2
