"""Core Pydantic data models and time helpers for BaySync."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field, model_validator


def parse_time_to_minutes(time_str: str) -> int:
    """Convert an 'HH:MM' 24-hour string into minutes since midnight."""
    parts = time_str.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Expected HH:MM time string, got {time_str!r}")
    hours, minutes = int(parts[0]), int(parts[1])
    if not (0 <= hours <= 23 and 0 <= minutes <= 59):
        raise ValueError(f"Time out of range: {time_str!r}")
    return hours * 60 + minutes


def minutes_to_time(total_minutes: int) -> str:
    """Convert minutes since midnight into an 'HH:MM' 24-hour string."""
    if total_minutes < 0:
        raise ValueError(f"Minutes cannot be negative: {total_minutes}")
    hours, minutes = divmod(total_minutes, 60)
    return f"{hours:02d}:{minutes:02d}"


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Bay(BaseModel):
    """A physical service bay in the workshop."""

    id: str
    name: str
    bay_type: Literal["lift", "rig"]


class Technician(BaseModel):
    """A service technician with a set of certified skills."""

    id: str
    name: str
    skills: list[str]
    available: bool = True

    def has_skill(self, skill: str) -> bool:
        """Check whether the technician holds the requested skill (case-insensitive)."""
        target = skill.strip().lower()
        return any(s.strip().lower() == target for s in self.skills)


class Part(BaseModel):
    """A required spare part and its expected arrival time."""

    id: str
    name: str
    eta: str = "09:00"
    available_today: bool = True

    @model_validator(mode="after")
    def _validate_eta(self) -> "Part":
        parse_time_to_minutes(self.eta)
        return self


class Job(BaseModel):
    """A customer vehicle service job to be scheduled."""

    id: str
    name: str
    bay_type: Literal["lift", "rig", "any"]
    required_skill: str
    duration_minutes: int = Field(gt=0)
    priority: int = Field(ge=1, le=3)
    promised_deadline: str
    required_part_id: str | None = None
    customer_name: str = ""

    @model_validator(mode="after")
    def _validate_deadline(self) -> "Job":
        parse_time_to_minutes(self.promised_deadline)
        return self


class ScheduledJob(BaseModel):
    """A single job assignment on a bay with a technician and time window."""

    job_id: str
    bay_id: str
    technician_id: str
    start_time: str
    end_time: str
    day_offset: int = Field(default=0, ge=0)
    status: Literal["scheduled", "in_progress", "completed", "deferred"] = "scheduled"

    @model_validator(mode="after")
    def _validate_times(self) -> "ScheduledJob":
        start = parse_time_to_minutes(self.start_time)
        end = parse_time_to_minutes(self.end_time)
        if end <= start:
            raise ValueError(
                f"end_time ({self.end_time}) must be after start_time ({self.start_time})"
            )
        return self


class Plan(BaseModel):
    """A complete workshop schedule covering all known jobs."""

    plan_id: str
    shift_start: str = "09:00"
    shift_end: str = "16:00"
    assignments: list[ScheduledJob]
    approved: bool = False
    created_at: str = Field(default_factory=utc_now_iso)

    def get_assignment(self, job_id: str) -> ScheduledJob | None:
        """Return the scheduled entry for a job ID, if present."""
        for item in self.assignments:
            if item.job_id == job_id:
                return item
        return None


class Event(BaseModel):
    """A real-time workshop disruption reported to BaySync."""

    event_type: Literal["tech_absent", "part_delay", "walk_in", "no_show"]
    reported_at: str = "09:15"
    technician_id: str | None = None
    part_id: str | None = None
    new_eta: str | None = None
    job_id: str | None = None
    walk_in_job: Job | None = None
    description: str = ""

    @model_validator(mode="after")
    def _validate_event_fields(self) -> "Event":
        parse_time_to_minutes(self.reported_at)
        if self.new_eta is not None:
            parse_time_to_minutes(self.new_eta)
        return self


class RippleImpact(BaseModel):
    """Impact assessment for a single job caused by one or more events."""

    job_id: str
    impact_type: Literal["direct", "cascade"]
    severity: int = Field(ge=0, le=100)
    reason: str
    slack_lost_minutes: int = 0


class ChangeLogEntry(BaseModel):
    """Audit trail entry for every proposed, approved, or rejected plan."""

    timestamp: str = Field(default_factory=utc_now_iso)
    action: Literal["proposed", "approved", "rejected"]
    events: list[Event]
    summary: str
    approved_by: str | None = None
    plan_id: str


class PlanMetrics(BaseModel):
    """Operational KPIs computed for a candidate or active schedule."""

    today_completed: int
    total_jobs: int
    completion_pct: float
    deferred_count: int
    moves_count: int
    idle_bay_minutes: int
    overtime_minutes: int
    tardy_minutes: int
    solve_time_ms: float = 0.0


class PlanAlternative(BaseModel):
    """A solver-generated candidate plan paired with its trade-off label and KPIs."""

    label: str
    description: str
    plan: Plan
    metrics: PlanMetrics


class RiskAssessment(BaseModel):
    """Autonomy classification determining auto-apply vs. mandatory manager approval."""

    risk_level: Literal["low", "high"]
    reasons: list[str]
    auto_applied: bool = False


class ShopState(BaseModel):
    """Root persistent state for the service centre."""

    shift_start: str = "09:00"
    shift_end: str = "16:00"
    bays: list[Bay]
    technicians: list[Technician]
    parts: list[Part]
    jobs: list[Job]
    active_plan: Plan
    proposed_plan: Plan | None = None
    alternative_plans: list[PlanAlternative] = Field(default_factory=list)
    changelog: list[ChangeLogEntry] = Field(default_factory=list)
