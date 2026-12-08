"""LLM-powered disruption intake agent with deterministic offline fallback."""

from __future__ import annotations

import os
import re
from typing import Literal

from dotenv import load_dotenv
from google import genai
from google.genai import types
from pydantic import BaseModel

from baysync.models import Event, Job, ShopState, minutes_to_time, parse_time_to_minutes

DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"


class IntakeResult(BaseModel):
    """Structured output returned by the disruption intake agent."""

    events: list[Event]
    source: Literal["gemini", "offline_fallback"]


class _EventListSchema(BaseModel):
    events: list[Event]


def get_gemini_client() -> tuple[genai.Client, str] | None:
    """Return an initialized Gemini client and model name from .env, or None if offline."""
    load_dotenv()
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None
    model_name = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
    client = genai.Client(api_key=api_key)
    return client, model_name


def parse_disruption(
    text: str,
    state: ShopState,
    default_time: str = "09:15",
    use_llm: bool = True,
) -> IntakeResult:
    """Parse free-text disruption notes into structured Events.

    Uses Gemini when ``GEMINI_API_KEY`` is set and ``use_llm`` is True, and
    always falls back to the deterministic local parser if offline or on error.
    """
    if use_llm:
        client_pair = get_gemini_client()
        if client_pair is not None:
            client, model_name = client_pair
            try:
                events = _parse_with_gemini(client, model_name, text, state, default_time)
                if events:
                    return IntakeResult(events=events, source="gemini")
            except Exception:
                # Fall back cleanly to offline parser on API/network/schema errors.
                pass

    events = offline_parse_disruption(text, state, default_time=default_time)
    return IntakeResult(events=events, source="offline_fallback")


def _parse_with_gemini(
    client: genai.Client,
    model_name: str,
    text: str,
    state: ShopState,
    default_time: str,
) -> list[Event]:
    techs = ", ".join(t.id for t in state.technicians)
    parts = ", ".join(f"{p.id} ({p.name})" for p in state.parts)
    jobs = ", ".join(f"{j.id} ({j.name})" for j in state.jobs)

    prompt = (
        "Extract workshop disruption events from the message below. "
        "Do NOT invent any schedule or assign bays/times; only extract events.\n"
        f"Known technicians: {techs}\n"
        f"Known parts: {parts}\n"
        f"Known jobs: {jobs}\n"
        f"Default reported_at if unspecified: {default_time} (24h HH:MM).\n"
        f"Message: {text}"
    )

    response = client.models.generate_content(
        model=model_name,
        contents=prompt,
        config=types.GenerateContentConfig(
            temperature=0.0,
            response_mime_type="application/json",
            response_schema=_EventListSchema,
        ),
    )
    if not response.text:
        return []
    parsed = _EventListSchema.model_validate_json(response.text)
    return parsed.events


def offline_parse_disruption(
    text: str,
    state: ShopState,
    default_time: str = "09:15",
) -> list[Event]:
    """Deterministic regex/keyword parser for offline operation."""
    events: list[Event] = []
    reported_at = _extract_reported_time(text) or default_time

    # Split compound inputs (e.g. "Suresh absent and clutch kit ETA 13:00") into clauses.
    clauses = [c.strip() for c in re.split(r"\band\b|;|,", text, flags=re.IGNORECASE) if c.strip()]
    if not clauses:
        clauses = [text]

    seen_keys: set[tuple[str, str | None, str | None]] = set()

    for clause in clauses:
        lowered = clause.lower()

        # 1. Technician absence
        if any(kw in lowered for kw in ("absent", "sick", "leave", "unavailable", "off", "away")):
            for tech in state.technicians:
                if tech.name.lower() in lowered or tech.id.lower() in lowered:
                    key = ("tech_absent", tech.id, None)
                    if key not in seen_keys:
                        seen_keys.add(key)
                        events.append(
                            Event(
                                event_type="tech_absent",
                                reported_at=reported_at,
                                technician_id=tech.id,
                                description=clause,
                            )
                        )

        # 2. Part delay
        if any(kw in lowered for kw in ("eta", "delay", "late", "arriving", "moved", "part", "kit")):
            for part in state.parts:
                part_tokens = {part.id.lower(), part.name.lower(), part.id.lower().replace("_", " ")}
                if any(tok in lowered for tok in part_tokens):
                    eta = _extract_eta_time(clause) or _extract_eta_time(text)
                    if eta:
                        key = ("part_delay", part.id, eta)
                        if key not in seen_keys:
                            seen_keys.add(key)
                            events.append(
                                Event(
                                    event_type="part_delay",
                                    reported_at=reported_at,
                                    part_id=part.id,
                                    new_eta=eta,
                                    description=clause,
                                )
                            )

        # 3. Customer no-show
        if any(kw in lowered for kw in ("no-show", "no show", "noshow", "cancel", "didn't show")):
            for job in state.jobs:
                if re.search(rf"\b{re.escape(job.id.lower())}\b", lowered) or job.name.lower() in lowered:
                    key = ("no_show", job.id, None)
                    if key not in seen_keys:
                        seen_keys.add(key)
                        events.append(
                            Event(
                                event_type="no_show",
                                reported_at=reported_at,
                                job_id=job.id,
                                description=clause,
                            )
                        )

        # 4. Walk-in job
        if any(kw in lowered for kw in ("walk-in", "walk in", "walkin")):
            walk_job = _build_walk_in_job(clause, state)
            key = ("walk_in", walk_job.id, None)
            if key not in seen_keys:
                seen_keys.add(key)
                events.append(
                    Event(
                        event_type="walk_in",
                        reported_at=reported_at,
                        walk_in_job=walk_job,
                        description=clause,
                    )
                )

    if not events:
        raise ValueError(f"Could not extract any known disruption event from: {text!r}")
    return events


def _extract_time_tokens(text: str) -> list[str]:
    """Extract HH:MM or simple 12h/24h time expressions into normalized 'HH:MM'."""
    results: list[str] = []
    for match in re.finditer(r"\b(\d{1,2}):(\d{2})\s*(am|pm)?\b", text, flags=re.IGNORECASE):
        hour, minute, meridiem = int(match.group(1)), int(match.group(2)), match.group(3)
        if meridiem:
            meridiem = meridiem.lower()
            if meridiem == "pm" and hour < 12:
                hour += 12
            elif meridiem == "am" and hour == 12:
                hour = 0
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            results.append(minutes_to_time(hour * 60 + minute))
    return results


def _extract_reported_time(text: str) -> str | None:
    match = re.search(r"\bat\s+(\d{1,2}:\d{2}(?:\s*(?:am|pm))?)\b", text, flags=re.IGNORECASE)
    if match:
        tokens = _extract_time_tokens(match.group(1))
        if tokens:
            return tokens[0]
    return None


def _extract_eta_time(text: str) -> str | None:
    # Prefer times occurring after "eta", "to", or "until".
    eta_match = re.search(
        r"(?:eta|to|until)\s+(\d{1,2}:\d{2}(?:\s*(?:am|pm))?)",
        text,
        flags=re.IGNORECASE,
    )
    if eta_match:
        tokens = _extract_time_tokens(eta_match.group(1))
        if tokens:
            return tokens[0]
    tokens = _extract_time_tokens(text)
    if tokens:
        return tokens[-1]
    return None


def _build_walk_in_job(clause: str, state: ShopState) -> Job:
    lowered = clause.lower()
    skill = "oil"
    for candidate in ("brakes", "diagnostics", "alignment", "clutch", "ac", "suspension", "oil"):
        if candidate in lowered:
            skill = candidate
            break

    bay_type: Literal["lift", "rig", "any"] = "rig" if skill == "alignment" else "lift"
    existing_ids = {j.id for j in state.jobs}
    idx = 1
    while f"W{idx}" in existing_ids:
        idx += 1

    dur_match = re.search(r"(\d+)\s*(?:min|m\b)", lowered)
    duration = int(dur_match.group(1)) if dur_match else 60

    return Job(
        id=f"W{idx}",
        name=f"Walk-in ({skill})",
        bay_type=bay_type,
        required_skill=skill,
        duration_minutes=duration,
        priority=2,
        promised_deadline=minutes_to_time(parse_time_to_minutes(state.shift_end)),
        customer_name="Walk-in Customer",
    )
