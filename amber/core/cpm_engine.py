"""Critical Path Method (CPM) Schedule Calculation Engine for Amber Computer.

Uses NetworkX to build activity DAGs, perform forward and backward passes,
compute Early/Late dates, Total Float, Free Float, and forecast schedule slippage
and negative float (TF < 0) per docs/AI_ARCHITECTURE.md Section 3.4.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

import networkx as nx
from pydantic import BaseModel, Field

logger = logging.getLogger("amber.core.cpm_engine")


class CPMActivity(BaseModel):
    """Activity representation in a Primavera P6 CPM network."""

    activity_id: str
    activity_name: str
    duration_days: int = Field(ge=0)
    predecessors: List[str] = Field(default_factory=list)
    successors: List[str] = Field(default_factory=list)
    early_start_day: int = 0
    early_finish_day: int = 0
    late_start_day: int = 0
    late_finish_day: int = 0
    total_float_days: int = 0
    free_float_days: int = 0
    is_critical: bool = False
    early_start_date: Optional[str] = None
    early_finish_date: Optional[str] = None
    late_start_date: Optional[str] = None
    late_finish_date: Optional[str] = None

    model_config = {"from_attributes": True}


class CPMScheduleResult(BaseModel):
    """Complete CPM network analysis result."""

    project_start_date: str
    project_early_finish_date: str
    project_duration_days: int
    target_finish_day: Optional[int] = None
    target_finish_date: Optional[str] = None
    critical_path: List[str]
    has_negative_float: bool
    min_total_float_days: int
    activities: Dict[str, CPMActivity]
    delayed_activities: List[str] = Field(default_factory=list)


class CPMEngine:
    """NetworkX-based Critical Path Method forward/backward pass solver."""

    def __init__(
        self,
        base_start_date: str = "2027-02-01",
        target_finish_date: Optional[str] = None,
    ):
        """Initialize CPM solver.

        Args:
            base_start_date: Project baseline start date in 'YYYY-MM-DD' or ISO-8601.
            target_finish_date: Optional mandatory contractual finish date.
        """
        self.base_start_date = base_start_date.split("T")[0]
        self.target_finish_date = target_finish_date.split("T")[0] if target_finish_date else None
        self.graph = nx.DiGraph()
        self.activities: Dict[str, CPMActivity] = {}

    def add_activity(
        self,
        activity_id: str,
        activity_name: str,
        duration_days: int,
        predecessors: Optional[List[str]] = None,
    ) -> None:
        """Register an activity with duration and predecessor dependencies."""
        preds = predecessors or []
        act = CPMActivity(
            activity_id=activity_id,
            activity_name=activity_name,
            duration_days=duration_days,
            predecessors=preds,
        )
        self.activities[activity_id] = act
        self.graph.add_node(activity_id, duration=duration_days, name=activity_name)
        for pred in preds:
            self.graph.add_edge(pred, activity_id)

    def load_schedule_data(self, schedule_dict: Dict[str, Any]) -> None:
        """Load schedule activities from parsed master_cpm_schedule.json dict."""
        if "project_start_date" in schedule_dict:
            self.base_start_date = schedule_dict["project_start_date"].split("T")[0]
        # Float is measured against the schedule's own target finish; the contractual outside date is only the fallback anchor.
        anchor = schedule_dict.get("target_finish_date") or schedule_dict.get("must_finish_by_date")
        if anchor:
            self.target_finish_date = str(anchor).split("T")[0]

        for act_raw in schedule_dict.get("activities", []):
            self.add_activity(
                activity_id=act_raw["activity_id"],
                activity_name=act_raw.get("activity_name", act_raw["activity_id"]),
                duration_days=int(act_raw.get("duration_days", 0)),
                predecessors=act_raw.get("predecessors", []),
            )

    def set_duration(self, activity_id: str, duration_days: int) -> None:
        """Change one activity's duration (a what-if). Call solve() again to see the effect."""
        if activity_id not in self.activities:
            raise KeyError(f"Activity '{activity_id}' not found in schedule")
        self.activities[activity_id].duration_days = int(duration_days)
        self.graph.nodes[activity_id]["duration"] = int(duration_days)

    def _day_to_date(self, day_offset: int) -> str:
        """Convert day offset from base_start_date into 'YYYY-MM-DD'."""
        start_dt = datetime.strptime(self.base_start_date, "%Y-%m-%d")
        target_dt = start_dt + timedelta(days=day_offset)
        return target_dt.strftime("%Y-%m-%d")

    def _date_to_day(self, date_str: str) -> int:
        """Convert 'YYYY-MM-DD' to day offset from base_start_date."""
        start_dt = datetime.strptime(self.base_start_date, "%Y-%m-%d")
        target_dt = datetime.strptime(date_str, "%Y-%m-%d")
        return (target_dt - start_dt).days

    def solve(self) -> CPMScheduleResult:
        """Execute forward and backward pass, computing dates and floats.

        Returns:
            CPMScheduleResult containing complete activity metrics and critical path.
        """
        if not nx.is_directed_acyclic_graph(self.graph):
            cycles = list(nx.simple_cycles(self.graph))
            raise ValueError(f"CPM Network has cyclical dependencies: {cycles}")

        # Topologically sorted node order
        topo_order = list(nx.topological_sort(self.graph))

        # 1. Forward Pass
        for node in topo_order:
            duration = self.graph.nodes[node]["duration"]
            preds = list(self.graph.predecessors(node))
            if not preds:
                es = 0
            else:
                es = max(self.activities[p].early_finish_day for p in preds)
            ef = es + duration

            self.activities[node].early_start_day = es
            self.activities[node].early_finish_day = ef
            self.activities[node].early_start_date = self._day_to_date(es)
            self.activities[node].early_finish_date = self._day_to_date(ef)

        # Total unconstrained project duration
        project_duration = max(self.activities[n].early_finish_day for n in topo_order)

        # 2. Backward Pass
        # If target_finish_date is provided, anchor the end date to the target
        if self.target_finish_date:
            target_finish_day = self._date_to_day(self.target_finish_date)
        else:
            target_finish_day = project_duration

        reverse_topo = list(reversed(topo_order))
        for node in reverse_topo:
            duration = self.graph.nodes[node]["duration"]
            succs = list(self.graph.successors(node))
            self.activities[node].successors = succs

            if not succs:
                lf = target_finish_day
            else:
                lf = min(self.activities[s].late_start_day for s in succs)
            ls = lf - duration

            self.activities[node].late_start_day = ls
            self.activities[node].late_finish_day = lf
            self.activities[node].late_start_date = self._day_to_date(ls)
            self.activities[node].late_finish_date = self._day_to_date(lf)

            # Total Float = Late Start - Early Start = Late Finish - Early Finish
            tf = ls - self.activities[node].early_start_day
            self.activities[node].total_float_days = tf

            # Free Float = min(ES of successors) - EF (or LF - EF if terminal)
            if succs:
                ff = min(self.activities[s].early_start_day for s in succs) - self.activities[node].early_finish_day
            else:
                ff = target_finish_day - self.activities[node].early_finish_day
            self.activities[node].free_float_days = max(0, ff)

        # Critical path identification: activities with minimum total float
        min_float = min(self.activities[n].total_float_days for n in topo_order)
        critical_threshold = max(0, min_float) if min_float > 0 else min_float
        
        critical_path = [
            n for n in topo_order if self.activities[n].total_float_days <= critical_threshold
        ]
        for n in topo_order:
            self.activities[n].is_critical = (n in critical_path)

        delayed_acts = [
            n for n in topo_order if self.activities[n].total_float_days < 0
        ]

        return CPMScheduleResult(
            project_start_date=self.base_start_date,
            project_early_finish_date=self._day_to_date(project_duration),
            project_duration_days=project_duration,
            target_finish_day=target_finish_day,
            target_finish_date=self.target_finish_date or self._day_to_date(target_finish_day),
            critical_path=critical_path,
            has_negative_float=len(delayed_acts) > 0,
            min_total_float_days=min_float,
            activities={k: v.model_copy() for k, v in self.activities.items()},
            delayed_activities=delayed_acts,
        )

    def forecast_lead_time_slip(
        self,
        activity_id: str,
        additional_days: int,
    ) -> Tuple[CPMScheduleResult, int]:
        """Simulate a lead time delay on an activity and recompute CPM network.

        Args:
            activity_id: Target activity (e.g. 'ACT-200' fabrication)
            additional_days: Days added to duration

        Returns:
            Tuple of (new_cpm_result, project_finish_variance_days)
        """
        baseline_result = self.solve()
        orig_finish = baseline_result.project_duration_days

        if activity_id not in self.activities:
            raise KeyError(f"Activity '{activity_id}' not found in schedule")

        # Update duration
        orig_dur = self.activities[activity_id].duration_days
        self.activities[activity_id].duration_days += additional_days
        self.graph.nodes[activity_id]["duration"] += additional_days

        # Re-solve with slip
        new_result = self.solve()
        variance = new_result.project_duration_days - orig_finish

        # Reset duration and restore baseline activity metrics
        self.activities[activity_id].duration_days = orig_dur
        self.graph.nodes[activity_id]["duration"] = orig_dur
        self.solve()

        return new_result, variance


def calculate_pert_duration(min_weeks: float, mode_weeks: float, max_weeks: float) -> float:
    """Compute PERT 3-point expected duration: (min + 4*mode + max) / 6."""
    return round((min_weeks + 4.0 * mode_weeks + max_weeks) / 6.0, 2)
