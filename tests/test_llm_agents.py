"""Unit tests for intake and comms agents (offline fallback and mocked Gemini)."""

from pathlib import Path
from types import SimpleNamespace

from baysync import intake
from baysync.comms import CommsDraft, draft_communications
from baysync.models import Event
from baysync.optimiser import solve_schedule
from baysync.ripple import analyze_ripple
from baysync.store import StateStore


def _load_seed(tmp_path: Path):
    seed_path = Path(__file__).resolve().parent.parent / "data" / "seed_shop.json"
    return StateStore(state_path=tmp_path / "shop_state.json", seed_path=seed_path).load()


def test_offline_intake_parses_compound_disruption(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    state = _load_seed(tmp_path)

    text = "At 09:15 Suresh is absent all day and clutch kit ETA moved to 13:00"
    result = intake.parse_disruption(text, state, use_llm=True)

    assert result.source == "offline_fallback"
    assert len(result.events) == 2

    types_found = {e.event_type: e for e in result.events}
    assert types_found["tech_absent"].technician_id == "Suresh"
    assert types_found["tech_absent"].reported_at == "09:15"
    assert types_found["part_delay"].part_id == "clutch_kit"
    assert types_found["part_delay"].new_eta == "13:00"


def test_offline_comms_drafts_manager_and_customer_messages(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    state = _load_seed(tmp_path)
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
    proposed = solve_schedule(state, events, reported_at="09:15")

    draft = draft_communications(state, events, impacts, proposed, use_llm=True)
    assert isinstance(draft, CommsDraft)
    assert draft.source == "offline_fallback"
    assert "6/7" in draft.manager_summary
    assert "J3" in draft.customer_messages
    assert "09:30" in draft.customer_messages["J3"]
    assert "J4" in draft.customer_messages
    assert "J6" in draft.customer_messages
    assert "J7" in draft.customer_messages
    assert "Suresh" in draft.technician_messages
    assert "Arun" in draft.technician_messages
    assert "Meena" in draft.technician_messages


def test_gemini_mock_path_and_error_fallback(tmp_path: Path, monkeypatch) -> None:
    state = _load_seed(tmp_path)

    class _FakeModels:
        def __init__(self, payload: str, should_fail: bool = False) -> None:
            self._payload = payload
            self._should_fail = should_fail

        def generate_content(self, **_kwargs):
            if self._should_fail:
                raise RuntimeError("Simulated network outage")
            return SimpleNamespace(text=self._payload)

    fake_json = (
        '{"events": [{"event_type": "tech_absent", "reported_at": "09:15", '
        '"technician_id": "Suresh", "description": "Suresh out"}]}'
    )
    fake_client = SimpleNamespace(models=_FakeModels(fake_json))
    monkeypatch.setattr(intake, "get_gemini_client", lambda: (fake_client, "gemini-3.8-flash"))

    res_ok = intake.parse_disruption("Suresh is out", state, use_llm=True)
    assert res_ok.source == "gemini"
    assert len(res_ok.events) == 1
    assert res_ok.events[0].technician_id == "Suresh"

    # When Gemini raises, intake must cleanly fall back to offline parser.
    failing_client = SimpleNamespace(models=_FakeModels("", should_fail=True))
    monkeypatch.setattr(
        intake, "get_gemini_client", lambda: (failing_client, "gemini-3.8-flash")
    )
    res_fb = intake.parse_disruption("Suresh absent at 09:15", state, use_llm=True)
    assert res_fb.source == "offline_fallback"
    assert res_fb.events[0].technician_id == "Suresh"
