"""Pure-Python SQL persistence layer for BaySync (MySQL via PyMySQL or SQLite)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import pymysql

from baysync.models import (
    Bay,
    ChangeLogEntry,
    Event,
    Job,
    Part,
    Plan,
    PlanAlternative,
    PlanMetrics,
    ScheduledJob,
    ShopState,
    Technician,
)

_MYSQL_DDL = [
    """CREATE TABLE IF NOT EXISTS shop_config (
      id INT PRIMARY KEY,
      shift_start VARCHAR(5) NOT NULL DEFAULT '09:00',
      shift_end VARCHAR(5) NOT NULL DEFAULT '16:00',
      active_plan_id VARCHAR(64) NOT NULL,
      proposed_plan_id VARCHAR(64) NULL
    )""",
    """CREATE TABLE IF NOT EXISTS bays (
      id VARCHAR(32) PRIMARY KEY,
      name VARCHAR(120) NOT NULL,
      bay_type VARCHAR(16) NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS technicians (
      id VARCHAR(64) PRIMARY KEY,
      name VARCHAR(120) NOT NULL,
      skills_json TEXT NOT NULL,
      available TINYINT(1) NOT NULL DEFAULT 1
    )""",
    """CREATE TABLE IF NOT EXISTS parts (
      id VARCHAR(64) PRIMARY KEY,
      name VARCHAR(120) NOT NULL,
      eta VARCHAR(5) NOT NULL DEFAULT '09:00',
      available_today TINYINT(1) NOT NULL DEFAULT 1
    )""",
    """CREATE TABLE IF NOT EXISTS jobs (
      id VARCHAR(32) PRIMARY KEY,
      name VARCHAR(160) NOT NULL,
      bay_type VARCHAR(16) NOT NULL,
      required_skill VARCHAR(64) NOT NULL,
      duration_minutes INT NOT NULL,
      priority INT NOT NULL,
      promised_deadline VARCHAR(5) NOT NULL,
      required_part_id VARCHAR(64) NULL,
      customer_name VARCHAR(120) NOT NULL DEFAULT ''
    )""",
    """CREATE TABLE IF NOT EXISTS plans (
      plan_id VARCHAR(64) PRIMARY KEY,
      role VARCHAR(24) NOT NULL,
      sort_order INT NOT NULL DEFAULT 0,
      label VARCHAR(120) NULL,
      description TEXT NULL,
      metrics_json TEXT NULL,
      shift_start VARCHAR(5) NOT NULL DEFAULT '09:00',
      shift_end VARCHAR(5) NOT NULL DEFAULT '16:00',
      approved TINYINT(1) NOT NULL DEFAULT 0,
      created_at VARCHAR(40) NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS scheduled_jobs (
      id INT AUTO_INCREMENT PRIMARY KEY,
      plan_id VARCHAR(64) NOT NULL,
      job_id VARCHAR(32) NOT NULL,
      bay_id VARCHAR(32) NOT NULL,
      technician_id VARCHAR(64) NOT NULL,
      start_time VARCHAR(5) NOT NULL,
      end_time VARCHAR(5) NOT NULL,0
      day_offset INT NOT NULL DEFAULT 0,
      status VARCHAR(24) NOT NULL DEFAULT 'scheduled',
      INDEX idx_sched_plan (plan_id)
    )""",
    """CREATE TABLE IF NOT EXISTS changelog (
      id INT AUTO_INCREMENT PRIMARY KEY,
      timestamp VARCHAR(40) NOT NULL,
      action VARCHAR(24) NOT NULL,
      events_json TEXT NOT NULL,
      summary TEXT NOT NULL,
      approved_by VARCHAR(120) NULL,
      plan_id VARCHAR(64) NOT NULL
    )""",
]

_SQLITE_DDL = [
    """CREATE TABLE IF NOT EXISTS shop_config (
      id INTEGER PRIMARY KEY,
      shift_start TEXT NOT NULL DEFAULT '09:00',
      shift_end TEXT NOT NULL DEFAULT '16:00',
      active_plan_id TEXT NOT NULL,
      proposed_plan_id TEXT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS bays (
      id TEXT PRIMARY KEY,
      name TEXT NOT NULL,
      bay_type TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS technicians (
      id TEXT PRIMARY KEY,
      name TEXT NOT NULL,
      skills_json TEXT NOT NULL,
      available INTEGER NOT NULL DEFAULT 1
    )""",
    """CREATE TABLE IF NOT EXISTS parts (
      id TEXT PRIMARY KEY,
      name TEXT NOT NULL,
      eta TEXT NOT NULL DEFAULT '09:00',
      available_today INTEGER NOT NULL DEFAULT 1
    )""",
    """CREATE TABLE IF NOT EXISTS jobs (
      id TEXT PRIMARY KEY,
      name TEXT NOT NULL,
      bay_type TEXT NOT NULL,
      required_skill TEXT NOT NULL,
      duration_minutes INTEGER NOT NULL,
      priority INTEGER NOT NULL,
      promised_deadline TEXT NOT NULL,
      required_part_id TEXT NULL,
      customer_name TEXT NOT NULL DEFAULT ''
    )""",
    """CREATE TABLE IF NOT EXISTS plans (
      plan_id TEXT PRIMARY KEY,
      role TEXT NOT NULL,
      sort_order INTEGER NOT NULL DEFAULT 0,
      label TEXT NULL,
      description TEXT NULL,
      metrics_json TEXT NULL,
      shift_start TEXT NOT NULL DEFAULT '09:00',
      shift_end TEXT NOT NULL DEFAULT '16:00',
      approved INTEGER NOT NULL DEFAULT 0,
      created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS scheduled_jobs (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      plan_id TEXT NOT NULL,
      job_id TEXT NOT NULL,
      bay_id TEXT NOT NULL,
      technician_id TEXT NOT NULL,
      start_time TEXT NOT NULL,
      end_time TEXT NOT NULL,
      day_offset INTEGER NOT NULL DEFAULT 0,
      status TEXT NOT NULL DEFAULT 'scheduled'
    )""",
    """CREATE TABLE IF NOT EXISTS changelog (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      timestamp TEXT NOT NULL,
      action TEXT NOT NULL,
      events_json TEXT NOT NULL,
      summary TEXT NOT NULL,
      approved_by TEXT NULL,
      plan_id TEXT NOT NULL
    )""",
]


class SqlStateBackend:
    """Reads and writes normalized ShopState tables via MySQL (PyMySQL) or SQLite."""

    def __init__(self, database_url: str, seed_path: Path) -> None:
        self.database_url = database_url
        self.seed_path = seed_path
        parsed = urlparse(database_url)
        scheme = parsed.scheme.split("+")[0].lower()

        if scheme == "mysql":
            self._driver = "mysql"
            self._ph = "%s"
            self._host = parsed.hostname or "127.0.0.1"
            self._port = parsed.port or 3306
            self._user = unquote(parsed.username or "root")
            self._password = unquote(parsed.password or "")
            self._database = parsed.path.lstrip("/") or "baysync"
            self._sqlite_path: str | None = None
        elif scheme == "sqlite":
            self._driver = "sqlite"
            self._ph = "?"
            raw_path = unquote(parsed.path or "")
            # Handle sqlite:///D:/... on Windows as well as relative sqlite:///data/baysync.db
            if len(raw_path) >= 3 and raw_path[0] == "/" and raw_path[2] == ":":
                raw_path = raw_path[1:]
            elif raw_path.startswith("/") and not parsed.netloc:
                raw_path = raw_path[1:]
            self._sqlite_path = raw_path or "data/baysync.db"
            if self._sqlite_path != ":memory:":
                Path(self._sqlite_path).parent.mkdir(parents=True, exist_ok=True)
            self._host = "local"
            self._port = 0
            self._user = ""
            self._password = ""
            self._database = Path(self._sqlite_path).name
        else:
            raise ValueError(
                f"Unsupported DATABASE_URL scheme {parsed.scheme!r}. Use 'mysql+pymysql://' or 'sqlite:///'."
            )

        self._ensure_schema()

    def info(self) -> dict[str, str]:
        return {
            "driver": self._driver,
            "database": self._database,
            "host": self._host,
        }

    def _connect(self) -> Any:
        if self._driver == "mysql":
            return pymysql.connect(
                host=self._host,
                port=self._port,
                user=self._user,
                password=self._password,
                database=self._database,
                charset="utf8mb4",
                autocommit=False,
            )
        assert self._sqlite_path is not None
        return sqlite3.connect(self._sqlite_path)

    def _ensure_schema(self) -> None:
        ddl_list = _MYSQL_DDL if self._driver == "mysql" else _SQLITE_DDL
        conn = self._connect()
        try:
            cur = conn.cursor()
            for stmt in ddl_list:
                cur.execute(stmt)
            conn.commit()
        finally:
            conn.close()

    def _q(self, sql_template: str) -> str:
        return sql_template.replace("{p}", self._ph)

    def load_state(self) -> ShopState | None:
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT shift_start, shift_end, active_plan_id, proposed_plan_id "
                "FROM shop_config WHERE id = 1"
            )
            cfg = cur.fetchone()
            if cfg is None:
                return None
            shift_start, shift_end, active_plan_id, proposed_plan_id = cfg

            cur.execute("SELECT id, name, bay_type FROM bays ORDER BY id")
            bays = [Bay(id=r[0], name=r[1], bay_type=r[2]) for r in cur.fetchall()]

            cur.execute("SELECT id, name, skills_json, available FROM technicians ORDER BY id")
            technicians = [
                Technician(
                    id=r[0],
                    name=r[1],
                    skills=json.loads(r[2]),
                    available=bool(r[3]),
                )
                for r in cur.fetchall()
            ]

            cur.execute("SELECT id, name, eta, available_today FROM parts ORDER BY id")
            parts = [
                Part(id=r[0], name=r[1], eta=r[2], available_today=bool(r[3]))
                for r in cur.fetchall()
            ]

            cur.execute(
                "SELECT id, name, bay_type, required_skill, duration_minutes, priority, "
                "promised_deadline, required_part_id, customer_name FROM jobs ORDER BY id"
            )
            jobs = [
                Job(
                    id=r[0],
                    name=r[1],
                    bay_type=r[2],
                    required_skill=r[3],
                    duration_minutes=int(r[4]),
                    priority=int(r[5]),
                    promised_deadline=r[6],
                    required_part_id=r[7],
                    customer_name=r[8] or "",
                )
                for r in cur.fetchall()
            ]

            cur.execute(
                "SELECT plan_id, job_id, bay_id, technician_id, start_time, end_time, day_offset, status "
                "FROM scheduled_jobs ORDER BY id"
            )
            sched_by_plan: dict[str, list[ScheduledJob]] = {}
            for r in cur.fetchall():
                sched_by_plan.setdefault(r[0], []).append(
                    ScheduledJob(
                        job_id=r[1],
                        bay_id=r[2],
                        technician_id=r[3],
                        start_time=r[4],
                        end_time=r[5],
                        day_offset=int(r[6]),
                        status=r[7],
                    )
                )

            cur.execute(
                "SELECT plan_id, role, sort_order, label, description, metrics_json, "
                "shift_start, shift_end, approved, created_at FROM plans ORDER BY sort_order, plan_id"
            )
            plan_rows = cur.fetchall()
            plans_by_id = {
                r[0]: Plan(
                    plan_id=r[0],
                    shift_start=r[6],
                    shift_end=r[7],
                    assignments=sched_by_plan.get(r[0], []),
                    approved=bool(r[8]),
                    created_at=r[9],
                )
                for r in plan_rows
            }

            active_plan = plans_by_id.get(active_plan_id)
            if active_plan is None:
                return None
            proposed_plan = plans_by_id.get(proposed_plan_id) if proposed_plan_id else None

            alternatives: list[PlanAlternative] = []
            for r in plan_rows:
                plan_id, role, _, label, desc, metrics_json = r[:6]
                if role in ("alternative", "proposed_alt") and metrics_json:
                    alternatives.append(
                        PlanAlternative(
                            label=label or plan_id,
                            description=desc or "",
                            plan=plans_by_id[plan_id],
                            metrics=PlanMetrics.model_validate_json(metrics_json),
                        )
                    )

            cur.execute(
                "SELECT timestamp, action, events_json, summary, approved_by, plan_id "
                "FROM changelog ORDER BY id"
            )
            changelog = [
                ChangeLogEntry(
                    timestamp=r[0],
                    action=r[1],
                    events=[Event.model_validate(ev) for ev in json.loads(r[2])],
                    summary=r[3],
                    approved_by=r[4],
                    plan_id=r[5],
                )
                for r in cur.fetchall()
            ]

            return ShopState(
                shift_start=shift_start,
                shift_end=shift_end,
                bays=bays,
                technicians=technicians,
                parts=parts,
                jobs=jobs,
                active_plan=active_plan,
                proposed_plan=proposed_plan,
                alternative_plans=alternatives,
                changelog=changelog,
            )
        finally:
            conn.close()

    def save_state(self, state: ShopState) -> None:
        conn = self._connect()
        try:
            cur = conn.cursor()
            for table in (
                "scheduled_jobs",
                "plans",
                "changelog",
                "jobs",
                "parts",
                "technicians",
                "bays",
                "shop_config",
            ):
                cur.execute(f"DELETE FROM {table}")

            cur.execute(
                self._q(
                    "INSERT INTO shop_config (id, shift_start, shift_end, active_plan_id, proposed_plan_id) "
                    "VALUES ({p}, {p}, {p}, {p}, {p})"
                ),
                (
                    1,
                    state.shift_start,
                    state.shift_end,
                    state.active_plan.plan_id,
                    state.proposed_plan.plan_id if state.proposed_plan else None,
                ),
            )

            for b in state.bays:
                cur.execute(
                    self._q("INSERT INTO bays (id, name, bay_type) VALUES ({p}, {p}, {p})"),
                    (b.id, b.name, b.bay_type),
                )

            for t in state.technicians:
                cur.execute(
                    self._q(
                        "INSERT INTO technicians (id, name, skills_json, available) "
                        "VALUES ({p}, {p}, {p}, {p})"
                    ),
                    (t.id, t.name, json.dumps(t.skills), int(t.available)),
                )

            for p in state.parts:
                cur.execute(
                    self._q(
                        "INSERT INTO parts (id, name, eta, available_today) "
                        "VALUES ({p}, {p}, {p}, {p})"
                    ),
                    (p.id, p.name, p.eta, int(p.available_today)),
                )

            for j in state.jobs:
                cur.execute(
                    self._q(
                        "INSERT INTO jobs (id, name, bay_type, required_skill, duration_minutes, "
                        "priority, promised_deadline, required_part_id, customer_name) "
                        "VALUES ({p}, {p}, {p}, {p}, {p}, {p}, {p}, {p}, {p})"
                    ),
                    (
                        j.id,
                        j.name,
                        j.bay_type,
                        j.required_skill,
                        j.duration_minutes,
                        j.priority,
                        j.promised_deadline,
                        j.required_part_id,
                        j.customer_name,
                    ),
                )

            written_plan_ids: set[str] = set()
            self._write_plan(cur, state.active_plan, role="active", written_plan_ids=written_plan_ids)

            alt_by_id = {alt.plan.plan_id: (idx, alt) for idx, alt in enumerate(state.alternative_plans)}
            if state.proposed_plan is not None:
                alt_entry = alt_by_id.get(state.proposed_plan.plan_id)
                self._write_plan(
                    cur,
                    state.proposed_plan,
                    role="proposed_alt" if alt_entry else "proposed",
                    written_plan_ids=written_plan_ids,
                    sort_order=alt_entry[0] if alt_entry else 0,
                    label=alt_entry[1].label if alt_entry else None,
                    description=alt_entry[1].description if alt_entry else None,
                    metrics=alt_entry[1].metrics if alt_entry else None,
                )

            for idx, alt in enumerate(state.alternative_plans):
                if alt.plan.plan_id not in written_plan_ids:
                    self._write_plan(
                        cur,
                        alt.plan,
                        role="alternative",
                        written_plan_ids=written_plan_ids,
                        sort_order=idx,
                        label=alt.label,
                        description=alt.description,
                        metrics=alt.metrics,
                    )

            for entry in state.changelog:
                cur.execute(
                    self._q(
                        "INSERT INTO changelog (timestamp, action, events_json, summary, approved_by, plan_id) "
                        "VALUES ({p}, {p}, {p}, {p}, {p}, {p})"
                    ),
                    (
                        entry.timestamp,
                        entry.action,
                        json.dumps([e.model_dump(mode="json") for e in entry.events]),
                        entry.summary,
                        entry.approved_by,
                        entry.plan_id,
                    ),
                )

            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _write_plan(
        self,
        cur: Any,
        plan: Plan,
        role: str,
        written_plan_ids: set[str],
        sort_order: int = 0,
        label: str | None = None,
        description: str | None = None,
        metrics: PlanMetrics | None = None,
    ) -> None:
        if plan.plan_id in written_plan_ids:
            return
        written_plan_ids.add(plan.plan_id)
        cur.execute(
            self._q(
                "INSERT INTO plans (plan_id, role, sort_order, label, description, metrics_json, "
                "shift_start, shift_end, approved, created_at) "
                "VALUES ({p}, {p}, {p}, {p}, {p}, {p}, {p}, {p}, {p}, {p})"
            ),
            (
                plan.plan_id,
                role,
                sort_order,
                label,
                description,
                metrics.model_dump_json() if metrics else None,
                plan.shift_start,
                plan.shift_end,
                int(plan.approved),
                plan.created_at,
            ),
        )
        for slot in plan.assignments:
            cur.execute(
                self._q(
                    "INSERT INTO scheduled_jobs (plan_id, job_id, bay_id, technician_id, "
                    "start_time, end_time, day_offset, status) "
                    "VALUES ({p}, {p}, {p}, {p}, {p}, {p}, {p}, {p})"
                ),
                (
                    plan.plan_id,
                    slot.job_id,
                    slot.bay_id,
                    slot.technician_id,
                    slot.start_time,
                    slot.end_time,
                    slot.day_offset,
                    slot.status,
                ),
            )
