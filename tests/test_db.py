"""Unit tests for the SQLAlchemy relational database backend (MySQL/SQLite)."""

from pathlib import Path

from fastapi.testclient import TestClient

from api import create_app
from baysync.orchestrator import BaySyncOrchestrator
from baysync.store import StateStore
from simulate import DEFAULT_SCENARIO


def test_sql_store_round_trip_and_approval(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    seed_path = Path(__file__).resolve().parent.parent / "data" / "seed_shop.json"
    db_file = tmp_path / "baysync_test.db"

    store = StateStore(state_path=db_file, seed_path=seed_path)
    assert store.backend_info()["driver"] == "sqlite"

    initial = store.load()
    assert initial.active_plan.plan_id == "plan-initial"
    assert len(initial.jobs) == 7
    assert db_file.exists()

    orch = BaySyncOrchestrator(store=store)
    bundle = orch.propose_from_text(DEFAULT_SCENARIO, use_llm=False)
    assert len(bundle.alternatives) >= 2

    # Switch alternative and approve in SQL
    alt_id = bundle.alternatives[1].plan.plan_id
    orch.select_alternative(alt_id)
    committed = orch.approve(approved_by="SQL Manager")

    # Reload from a fresh StateStore instance pointing to the same SQLite DB
    reloaded = StateStore(state_path=db_file, seed_path=seed_path).load()
    assert reloaded.active_plan.plan_id == alt_id
    assert reloaded.active_plan.approved is True
    assert reloaded.proposed_plan is None
    assert reloaded.alternative_plans == []
    assert any(t.id == "Suresh" and not t.available for t in reloaded.technicians)
    assert [c.action for c in reloaded.changelog] == ["proposed", "approved"]
    assert committed.active_plan.plan_id == reloaded.active_plan.plan_id


def test_api_reports_sql_backend_in_health(tmp_path: Path) -> None:
    seed_path = Path(__file__).resolve().parent.parent / "data" / "seed_shop.json"
    db_url = f"sqlite:///{(tmp_path / 'api_test.db').as_posix()}"
    app = create_app(seed_path=seed_path, database_url=db_url)
    client = TestClient(app)

    health = client.get("/health").json()
    assert health["status"] == "ok"
    assert health["db"]["driver"] == "sqlite"

    snap = client.get("/api/state").json()
    assert snap["db_info"]["driver"] == "sqlite"
