"""Integration tests for the BaySync FastAPI REST + WebSocket backend."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from api import create_app


def _make_client(tmp_path: Path) -> TestClient:
    seed_path = Path(__file__).resolve().parent.parent / "data" / "seed_shop.json"
    app = create_app(state_path=tmp_path / "shop_state.json", seed_path=seed_path)
    return TestClient(app)


def test_health_state_and_reset(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    assert client.get("/health").json()["status"] == "ok"

    snap = client.get("/api/state").json()
    assert snap["state"]["active_plan"]["plan_id"] == "plan-initial"
    assert snap["proposal_view"] is None

    reset_snap = client.post("/api/reset").json()
    assert reset_snap["state"]["active_plan"]["plan_id"] == "plan-initial"


def test_disruption_alternatives_override_and_approve(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    client = _make_client(tmp_path)

    # Low-risk 15m part delay auto-applies when enabled.
    low_res = client.post(
        "/api/disruptions",
        json={
            "text": "At 09:15 clutch kit ETA moved to 11:15",
            "use_llm": False,
            "auto_apply_low_risk": True,
        },
    )
    assert low_res.status_code == 200
    low_data = low_res.json()
    assert low_data["bundle"]["risk"]["risk_level"] == "low"
    assert low_data["bundle"]["risk"]["auto_applied"] is True
    assert low_data["snapshot"]["state"]["proposed_plan"] is None

    # Reset and trigger high-risk 09:15 scenario -> staged for manager approval.
    client.post("/api/reset")
    high_res = client.post(
        "/api/disruptions",
        json={
            "text": "At 09:15 Suresh is absent all day and clutch kit ETA moved to 13:00",
            "use_llm": False,
            "auto_apply_low_risk": True,
        },
    )
    assert high_res.status_code == 200
    high_data = high_res.json()
    assert high_data["bundle"]["risk"]["risk_level"] == "high"
    assert high_data["bundle"]["risk"]["auto_applied"] is False
    assert high_data["snapshot"]["proposal_view"] is not None
    assert len(high_data["snapshot"]["proposal_view"]["graph"]["nodes"]) >= 7

    # Switch to second alternative.
    alt_id = high_data["bundle"]["alternatives"][1]["plan"]["plan_id"]
    sel_res = client.post("/api/proposal/select", json={"plan_id": alt_id})
    assert sel_res.status_code == 200
    assert sel_res.json()["state"]["proposed_plan"]["plan_id"] == alt_id

    # Invalid manual override (assigning absent Suresh) must be rejected with 422.
    bad_override = client.post(
        "/api/proposal/override",
        json={
            "job_id": "J6",
            "bay_id": "B2",
            "technician_id": "Suresh",
            "start_time": "10:30",
            "day_offset": 0,
        },
    )
    assert bad_override.status_code == 422

    # Approve staged proposal.
    app_res = client.post("/api/proposal/approve", json={"approved_by": "API Manager"})
    assert app_res.status_code == 200
    assert app_res.json()["state"]["active_plan"]["plan_id"] == alt_id
    assert app_res.json()["state"]["proposed_plan"] is None


def test_structured_webhook_reject_and_benchmark(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    client = _make_client(tmp_path)

    ev_res = client.post(
        "/api/events",
        json={
            "events": [
                {"event_type": "tech_absent", "reported_at": "09:15", "technician_id": "Suresh"}
            ],
            "use_llm": False,
            "auto_apply_low_risk": True,
        },
    )
    assert ev_res.status_code == 200
    assert ev_res.json()["snapshot"]["state"]["proposed_plan"] is not None

    rej_res = client.post(
        "/api/proposal/reject",
        json={"rejected_by": "Manager", "reason": "Keep original"},
    )
    assert rej_res.status_code == 200
    assert rej_res.json()["state"]["active_plan"]["plan_id"] == "plan-initial"
    assert rej_res.json()["state"]["proposed_plan"] is None

    bench_res = client.get("/api/benchmark")
    assert bench_res.status_code == 200
    assert len(bench_res.json()["scenarios"]) == 4


def test_websocket_receives_snapshot_and_live_broadcast(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    client = _make_client(tmp_path)

    with client.websocket_connect("/ws") as ws:
        initial = ws.receive_json()
        assert initial["event"] == "snapshot"
        assert initial["data"]["state"]["active_plan"]["plan_id"] == "plan-initial"

        client.post(
            "/api/disruptions",
            json={
                "text": "At 09:15 Suresh is absent all day and clutch kit ETA moved to 13:00",
                "use_llm": False,
                "auto_apply_low_risk": True,
            },
        )
        broadcast = ws.receive_json()
        assert broadcast["event"] == "proposal_staged"
        assert broadcast["data"]["state"]["proposed_plan"] is not None
