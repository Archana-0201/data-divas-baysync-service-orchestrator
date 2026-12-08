"""FastAPI REST + WebSocket backend for real-time BaySync orchestration."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from baysync.benchmark import BenchmarkReport, run_benchmark_suite
from baysync.comms import CommsDraft, ScheduleDiff, compute_schedule_diffs, draft_communications
from baysync.models import (
    Event,
    PlanMetrics,
    RippleImpact,
    RiskAssessment,
    ShopState,
    minutes_to_time,
    parse_time_to_minutes,
)
from baysync.optimiser import compute_plan_metrics
from baysync.orchestrator import BaySyncOrchestrator, ProposalBundle, assess_proposal_risk
from baysync.ripple import analyze_ripple, build_dependency_graph
from baysync.store import DEFAULT_SEED_PATH, DEFAULT_STATE_PATH, StateStore


class DisruptionTextRequest(BaseModel):
    """Free-text disruption payload submitted by an advisor or external alert."""

    text: str = Field(min_length=1)
    default_time: str = "09:15"
    use_llm: bool = True
    auto_apply_low_risk: bool = True


class StructuredEventsRequest(BaseModel):
    """Structured webhook payload from DMS, parts inventory, or HR systems."""

    events: list[Event] = Field(min_length=1)
    source: str = "webhook"
    use_llm: bool = True
    auto_apply_low_risk: bool = True


class SelectAlternativeRequest(BaseModel):
    plan_id: str


class ManualOverrideRequest(BaseModel):
    job_id: str
    bay_id: str
    technician_id: str
    start_time: str
    day_offset: int = Field(default=0, ge=0, le=1)


class ApproveRequest(BaseModel):
    approved_by: str = "Service Manager"


class RejectRequest(BaseModel):
    rejected_by: str = "Service Manager"
    reason: str = "Rejected by manager"


class GraphNodeDTO(BaseModel):
    id: str
    kind: str
    label: str
    impact_type: str


class GraphEdgeDTO(BaseModel):
    source: str
    target: str
    relations: list[str]


class DependencyGraphDTO(BaseModel):
    nodes: list[GraphNodeDTO]
    edges: list[GraphEdgeDTO]


class ProposalViewDTO(BaseModel):
    events: list[Event]
    impacts: list[RippleImpact]
    graph: DependencyGraphDTO
    diffs: list[ScheduleDiff]
    risk: RiskAssessment
    comms: CommsDraft
    proposed_metrics: PlanMetrics


class StateSnapshotDTO(BaseModel):
    state: ShopState
    active_metrics: PlanMetrics
    proposal_view: ProposalViewDTO | None = None
    db_info: dict[str, str] = {}


class DisruptionResponseDTO(BaseModel):
    bundle: ProposalBundle
    snapshot: StateSnapshotDTO


class ConnectionManager:
    """Tracks active WebSocket clients and broadcasts live state updates."""

    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self._connections.add(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        self._connections.discard(websocket)

    async def broadcast(self, event: str, payload: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        message = {"event": event, "data": payload}
        for ws in list(self._connections):
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._connections.discard(ws)


def _serialize_graph(state: ShopState, events: list[Event]) -> tuple[DependencyGraphDTO, list[RippleImpact]]:
    graph, impacts = analyze_ripple(state, events) if events else (build_dependency_graph(state), [])
    impact_map = {imp.job_id: imp.impact_type for imp in impacts}

    nodes: list[GraphNodeDTO] = []
    for node_id, attrs in graph.nodes(data=True):
        if attrs.get("kind") == "part":
            part = attrs.get("part")
            label = f"Part: {part.name}" if part else node_id
            nodes.append(GraphNodeDTO(id=node_id, kind="part", label=label, impact_type="part"))
        else:
            job = attrs.get("job")
            label = f"{node_id}: {job.name}" if job else node_id
            nodes.append(
                GraphNodeDTO(
                    id=node_id,
                    kind="job",
                    label=label,
                    impact_type=impact_map.get(node_id, "unaffected"),
                )
            )

    edges = [
        GraphEdgeDTO(source=u, target=v, relations=list(attrs.get("relations", [])))
        for u, v, attrs in graph.edges(data=True)
    ]
    return DependencyGraphDTO(nodes=nodes, edges=edges), impacts


def _build_snapshot(
    state: ShopState,
    db_info: dict[str, str] | None = None,
) -> StateSnapshotDTO:
    active_metrics = compute_plan_metrics(state, state.active_plan)
    proposal_view: ProposalViewDTO | None = None

    if state.proposed_plan is not None:
        events = StateStore._events_for_plan(state, state.proposed_plan.plan_id)
        graph_dto, impacts = _serialize_graph(state, events)
        diffs = compute_schedule_diffs(state, state.proposed_plan)
        risk = assess_proposal_risk(state, events, state.proposed_plan, diffs)
        comms = draft_communications(state, events, impacts, state.proposed_plan, use_llm=False)
        proposed_metrics = compute_plan_metrics(state, state.proposed_plan)
        proposal_view = ProposalViewDTO(
            events=events,
            impacts=impacts,
            graph=graph_dto,
            diffs=diffs,
            risk=risk,
            comms=comms,
            proposed_metrics=proposed_metrics,
        )

    return StateSnapshotDTO(
        state=state,
        active_metrics=active_metrics,
        proposal_view=proposal_view,
        db_info=db_info or {},
    )


def create_app(
    state_path: Path | str = DEFAULT_STATE_PATH,
    seed_path: Path | str = DEFAULT_SEED_PATH,
    database_url: str | None = None,
) -> FastAPI:
    """Create and configure the BaySync FastAPI application."""
    api = FastAPI(
        title="BaySync Real-Time Orchestrator API",
        version="1.0.0",
        description="Event-driven REST + WebSocket backend for BaySync service bay scheduling.",
    )
    api.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    store = StateStore(state_path=state_path, seed_path=seed_path, database_url=database_url)
    orch = BaySyncOrchestrator(store=store)
    manager = ConnectionManager()
    state_lock = asyncio.Lock()

    def make_snapshot(st: ShopState) -> StateSnapshotDTO:
        return _build_snapshot(st, db_info=store.backend_info())

    @api.get("/health")
    async def health() -> dict[str, Any]:
        return {"status": "ok", "service": "BaySync API", "db": store.backend_info()}

    @api.get("/api/state", response_model=StateSnapshotDTO)
    async def get_state() -> StateSnapshotDTO:
        async with state_lock:
            return make_snapshot(store.load())

    @api.post("/api/reset", response_model=StateSnapshotDTO)
    async def reset_demo() -> StateSnapshotDTO:
        async with state_lock:
            snapshot = make_snapshot(store.reset_to_seed())
        await manager.broadcast("demo_reset", snapshot.model_dump())
        return snapshot

    @api.post("/api/disruptions", response_model=DisruptionResponseDTO)
    async def ingest_disruption(req: DisruptionTextRequest) -> DisruptionResponseDTO:
        async with state_lock:
            try:
                bundle = orch.propose_from_text(
                    req.text,
                    default_time=req.default_time,
                    use_llm=req.use_llm,
                    auto_apply_low_risk=req.auto_apply_low_risk,
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            snapshot = make_snapshot(store.load())

        event_name = "proposal_auto_applied" if bundle.risk.auto_applied else "proposal_staged"
        await manager.broadcast(event_name, snapshot.model_dump())
        return DisruptionResponseDTO(bundle=bundle, snapshot=snapshot)

    @api.post("/api/events", response_model=DisruptionResponseDTO)
    async def ingest_events(req: StructuredEventsRequest) -> DisruptionResponseDTO:
        async with state_lock:
            try:
                bundle = orch.propose_from_events(
                    events=req.events,
                    intake_source=req.source,
                    use_llm=req.use_llm,
                    auto_apply_low_risk=req.auto_apply_low_risk,
                )
            except Exception as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            snapshot = make_snapshot(store.load())

        event_name = "proposal_auto_applied" if bundle.risk.auto_applied else "proposal_staged"
        await manager.broadcast(event_name, snapshot.model_dump())
        return DisruptionResponseDTO(bundle=bundle, snapshot=snapshot)

    @api.post("/api/proposal/select", response_model=StateSnapshotDTO)
    async def select_alternative(req: SelectAlternativeRequest) -> StateSnapshotDTO:
        async with state_lock:
            try:
                updated = orch.select_alternative(req.plan_id)
            except ValueError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            snapshot = make_snapshot(updated)
        await manager.broadcast("alternative_selected", snapshot.model_dump())
        return snapshot

    @api.post("/api/proposal/override", response_model=StateSnapshotDTO)
    async def override_slot(req: ManualOverrideRequest) -> StateSnapshotDTO:
        async with state_lock:
            state = store.load()
            if state.proposed_plan is None:
                raise HTTPException(status_code=404, detail="No proposed plan is currently staged.")
            job_obj = next((j for j in state.jobs if j.id == req.job_id), None)
            if job_obj is None:
                raise HTTPException(status_code=404, detail=f"Unknown job '{req.job_id}'.")

            try:
                s_min = parse_time_to_minutes(req.start_time)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

            edited_plan = state.proposed_plan.model_copy(deep=True)
            found = False
            for slot in edited_plan.assignments:
                if slot.job_id == req.job_id:
                    slot.bay_id = req.bay_id
                    slot.technician_id = req.technician_id
                    slot.start_time = minutes_to_time(s_min)
                    slot.end_time = minutes_to_time(s_min + job_obj.duration_minutes)
                    slot.day_offset = req.day_offset
                    slot.status = "deferred" if req.day_offset > 0 else "scheduled"
                    found = True
                    break
            if not found:
                raise HTTPException(status_code=404, detail=f"Job '{req.job_id}' not in proposed plan.")

            events = StateStore._events_for_plan(state, state.proposed_plan.plan_id)
            violations = orch.apply_manual_override(edited_plan, events)
            if violations:
                raise HTTPException(status_code=422, detail=violations)
            snapshot = make_snapshot(store.load())

        await manager.broadcast("manual_override", snapshot.model_dump())
        return snapshot

    @api.post("/api/proposal/approve", response_model=StateSnapshotDTO)
    async def approve_proposal(req: ApproveRequest) -> StateSnapshotDTO:
        async with state_lock:
            try:
                committed = orch.approve(approved_by=req.approved_by)
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            snapshot = make_snapshot(committed)
        await manager.broadcast("proposal_approved", snapshot.model_dump())
        return snapshot

    @api.post("/api/proposal/reject", response_model=StateSnapshotDTO)
    async def reject_proposal(req: RejectRequest) -> StateSnapshotDTO:
        async with state_lock:
            try:
                updated = orch.reject(rejected_by=req.rejected_by, reason=req.reason)
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            snapshot = make_snapshot(updated)
        await manager.broadcast("proposal_rejected", snapshot.model_dump())
        return snapshot

    @api.get("/api/benchmark", response_model=BenchmarkReport)
    async def get_benchmark() -> BenchmarkReport:
        seed_raw = Path(seed_path).read_text(encoding="utf-8")
        seed_state = ShopState.model_validate_json(seed_raw)
        return run_benchmark_suite(seed_state)

    @api.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket) -> None:
        await manager.connect(websocket)
        try:
            snapshot = make_snapshot(store.load())
            await websocket.send_json({"event": "snapshot", "data": snapshot.model_dump()})
            while True:
                # Keep connection open and handle optional client pings.
                await websocket.receive_text()
        except WebSocketDisconnect:
            manager.disconnect(websocket)
        except Exception:
            manager.disconnect(websocket)

    dist_dir = Path(__file__).resolve().parent / "frontend" / "dist"
    assets_dir = dist_dir / "assets"
    if dist_dir.is_dir() and (dist_dir / "index.html").is_file():
        if assets_dir.is_dir():
            api.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @api.get("/")
        async def serve_spa_index() -> FileResponse:
            return FileResponse(str(dist_dir / "index.html"))

    return api


app = create_app()
