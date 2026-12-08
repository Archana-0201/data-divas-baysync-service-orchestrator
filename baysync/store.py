"""SQL (MySQL/PostgreSQL/SQLite) & JSON-backed state store and approval gate."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

from baysync.db import SqlStateBackend
from baysync.models import (
    ChangeLogEntry,
    Event,
    Plan,
    PlanAlternative,
    ShopState,
    utc_now_iso,
)

DEFAULT_SEED_PATH = Path(__file__).resolve().parent.parent / "data" / "seed_shop.json"
DEFAULT_STATE_PATH = Path(__file__).resolve().parent.parent / "data" / "shop_state.json"
DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "baysync.db"


def apply_events_to_state(state: ShopState, events: list[Event]) -> ShopState:
    """Return a deep copy of *state* with resource/job effects of *events* applied.

    This leaves ``active_plan`` untouched and is used both for what-if planning
    and for committing resource updates once a human approves a proposed plan.
    """
    updated = state.model_copy(deep=True)
    tech_by_id = {t.id.lower(): t for t in updated.technicians}
    part_by_id = {p.id.lower(): p for p in updated.parts}
    job_ids = {j.id for j in updated.jobs}

    for ev in events:
        if ev.event_type == "tech_absent" and ev.technician_id:
            tech = tech_by_id.get(ev.technician_id.lower())
            if tech is not None:
                tech.available = False

        elif ev.event_type == "part_delay" and ev.part_id and ev.new_eta:
            part = part_by_id.get(ev.part_id.lower())
            if part is not None:
                part.eta = ev.new_eta

        elif ev.event_type == "walk_in" and ev.walk_in_job is not None:
            if ev.walk_in_job.id not in job_ids:
                updated.jobs.append(ev.walk_in_job.model_copy(deep=True))
                job_ids.add(ev.walk_in_job.id)

        elif ev.event_type == "no_show" and ev.job_id:
            updated.jobs = [j for j in updated.jobs if j.id != ev.job_id]
            job_ids.discard(ev.job_id)

    return updated


class StateStore:
    """Persists ShopState to SQL (MySQL/SQLite/PostgreSQL) or JSON and enforces approval."""

    def __init__(
        self,
        state_path: Path | str = DEFAULT_STATE_PATH,
        seed_path: Path | str = DEFAULT_SEED_PATH,
        database_url: str | None = None,
    ) -> None:
        load_dotenv()
        self.state_path = Path(state_path)
        self.seed_path = Path(seed_path)
        self._sql: SqlStateBackend | None = None

        resolved_url = database_url
        if resolved_url is None:
            env_url = os.getenv("DATABASE_URL", "").strip()
            if self.state_path.suffix == ".db":
                resolved_url = f"sqlite:///{self.state_path.as_posix()}"
            elif self.state_path == DEFAULT_STATE_PATH:
                resolved_url = env_url or f"sqlite:///{DEFAULT_DB_PATH.as_posix()}"

        if resolved_url:
            self._sql = SqlStateBackend(database_url=resolved_url, seed_path=self.seed_path)

    def backend_info(self) -> dict[str, str]:
        """Return non-sensitive metadata describing the active storage backend."""
        if self._sql is not None:
            return self._sql.info()
        return {"driver": "json", "database": self.state_path.name, "host": "local"}

    def load(self) -> ShopState:
        """Load current state from SQL or JSON, initializing from seed JSON if needed."""
        if self._sql is not None:
            loaded = self._sql.load_state()
            if loaded is None:
                return self.reset_to_seed()
            return loaded
        if not self.state_path.exists():
            return self.reset_to_seed()
        raw = self.state_path.read_text(encoding="utf-8")
        return ShopState.model_validate_json(raw)

    def save(self, state: ShopState) -> None:
        """Persist *state* to the configured SQL database or JSON file."""
        if self._sql is not None:
            self._sql.save_state(state)
            return
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(state.model_dump_json(indent=2), encoding="utf-8")

    def reset_to_seed(self) -> ShopState:
        """Reset working state to the original seed scenario and save it."""
        raw = self.seed_path.read_text(encoding="utf-8")
        state = ShopState.model_validate_json(raw)
        self.save(state)
        return state

    def stage_proposal(
        self,
        proposed_plan: Plan,
        events: list[Event],
        summary: str,
        alternatives: list[PlanAlternative] | None = None,
    ) -> ShopState:
        """Stage a proposed plan without modifying the active schedule or resources."""
        state = self.load()
        staged = proposed_plan.model_copy(deep=True)
        staged.approved = False
        state.proposed_plan = staged
        state.alternative_plans = [alt.model_copy(deep=True) for alt in alternatives] if alternatives else []
        state.changelog.append(
            ChangeLogEntry(
                timestamp=utc_now_iso(),
                action="proposed",
                events=events,
                summary=summary,
                plan_id=staged.plan_id,
            )
        )
        self.save(state)
        return state

    def select_proposed_plan(self, plan_id: str) -> ShopState:
        """Switch the staged proposal to one of the generated *alternative_plans*."""
        state = self.load()
        chosen = next((alt for alt in state.alternative_plans if alt.plan.plan_id == plan_id), None)
        if chosen is None:
            raise ValueError(f"Alternative plan '{plan_id}' not found.")
        staged = chosen.plan.model_copy(deep=True)
        staged.approved = False
        state.proposed_plan = staged
        self.save(state)
        return state

    def update_proposed_plan(self, updated_plan: Plan) -> ShopState:
        """Persist a manager's manual edit to the currently staged proposal."""
        state = self.load()
        if state.proposed_plan is None:
            raise ValueError("No proposed plan is currently staged to edit.")
        staged = updated_plan.model_copy(deep=True)
        staged.approved = False
        state.proposed_plan = staged
        self.save(state)
        return state

    def approve_proposal(self, approved_by: str = "Service Manager") -> ShopState:
        """Commit the staged proposal as the active plan and log approval."""
        state = self.load()
        if state.proposed_plan is None:
            raise ValueError("No proposed plan is currently staged for approval.")

        proposal = state.proposed_plan.model_copy(deep=True)
        proposal.approved = True

        # Recover the events tied to this proposal so resource state updates only on approval.
        events = self._events_for_plan(state, proposal.plan_id)
        committed = apply_events_to_state(state, events)
        committed.active_plan = proposal
        committed.proposed_plan = None
        committed.alternative_plans = []
        committed.changelog.append(
            ChangeLogEntry(
                timestamp=utc_now_iso(),
                action="approved",
                events=events,
                summary=f"Approved plan {proposal.plan_id} by {approved_by}.",
                approved_by=approved_by,
                plan_id=proposal.plan_id,
            )
        )
        self.save(committed)
        return committed

    def reject_proposal(
        self,
        rejected_by: str = "Service Manager",
        reason: str = "Rejected by manager",
    ) -> ShopState:
        """Discard the staged proposal while leaving the active plan unchanged."""
        state = self.load()
        if state.proposed_plan is None:
            raise ValueError("No proposed plan is currently staged to reject.")

        plan_id = state.proposed_plan.plan_id
        events = self._events_for_plan(state, plan_id)
        state.proposed_plan = None
        state.alternative_plans = []
        state.changelog.append(
            ChangeLogEntry(
                timestamp=utc_now_iso(),
                action="rejected",
                events=events,
                summary=f"Rejected plan {plan_id} by {rejected_by}: {reason}",
                approved_by=rejected_by,
                plan_id=plan_id,
            )
        )
        self.save(state)
        return state

    @staticmethod
    def _events_for_plan(state: ShopState, plan_id: str) -> list[Event]:
        for entry in reversed(state.changelog):
            if entry.plan_id == plan_id and entry.action == "proposed":
                return entry.events
        for entry in reversed(state.changelog):
            if entry.action == "proposed":
                return entry.events
            if entry.action in ("approved", "rejected"):
                break
        return []
