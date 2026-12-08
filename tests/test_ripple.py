"""Unit tests for the NetworkX dependency graph and ripple analyzer."""

from pathlib import Path

from baysync.models import Event
from baysync.ripple import analyze_ripple, build_dependency_graph
from baysync.store import StateStore


def _load_seed_state(tmp_path: Path):
    seed_path = Path(__file__).resolve().parent.parent / "data" / "seed_shop.json"
    store = StateStore(state_path=tmp_path / "shop_state.json", seed_path=seed_path)
    return store.load()


def test_dependency_graph_edges(tmp_path: Path) -> None:
    state = _load_seed_state(tmp_path)
    graph = build_dependency_graph(state)

    # Bay 1 / Arun chain: J1 -> J4 -> J7
    assert graph.has_edge("J1", "J4")
    assert graph.has_edge("J4", "J7")
    assert "bay_sequence" in graph["J4"]["J7"]["relations"]
    assert "tech_sequence" in graph["J4"]["J7"]["relations"]

    # Bay 3 / Suresh chain: J3 -> J6
    assert graph.has_edge("J3", "J6")
    # Part dependency: part:clutch_kit -> J4
    assert graph.has_edge("part:clutch_kit", "J4")


def test_disruption_ripple_scenario(tmp_path: Path) -> None:
    state = _load_seed_state(tmp_path)
    events = [
        Event(event_type="tech_absent", reported_at="09:15", technician_id="Suresh"),
        Event(
            event_type="part_delay",
            reported_at="09:15",
            part_id="clutch_kit",
            new_eta="13:00",
        ),
    ]

    _, impacts = analyze_ripple(state, events)
    by_id = {imp.job_id: imp for imp in impacts}

    # J3, J4, J6 are direct; J7 (Arun's next job after J4) cascades.
    assert by_id["J3"].impact_type == "direct"
    assert by_id["J4"].impact_type == "direct"
    assert by_id["J6"].impact_type == "direct"
    assert by_id["J7"].impact_type == "cascade"
    assert "J1" not in by_id
    assert "J2" not in by_id

    # J4 and J6 (priority 3) rank highest overall.
    top_two = {impacts[0].job_id, impacts[1].job_id}
    assert top_two == {"J4", "J6"}
    assert all(0 <= imp.severity <= 100 for imp in impacts)
