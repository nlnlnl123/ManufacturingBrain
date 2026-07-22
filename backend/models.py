from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class IncidentListItem(BaseModel):
    incident_id: str
    equipment_id: str
    equipment_name: Optional[str] = None
    title: str
    status: str
    started_at: datetime
    duration_minutes: Optional[int] = None
    alarm_count: int
    workorder_id: Optional[str] = None


class IncidentTimelineEvent(BaseModel):
    type: str
    timestamp: datetime
    title: str
    description: str
    data: Dict[str, Any] = Field(default_factory=dict)


class IncidentTimelineResponse(BaseModel):
    incident_id: str
    correlation_id: Optional[str] = None
    equipment_id: str
    title: str
    status: str
    events: List[IncidentTimelineEvent]


class IncidentSummaryResponse(BaseModel):
    equipment_id: str
    open_incidents: int
    critical_incidents: int = 0
    warning_incidents: int = 0
    resolved_today: int
    risk_level: str = "normal"  # normal / warning / alert
    latest_incident: Optional[IncidentListItem] = None


class IncidentListResponse(BaseModel):
    items: List[IncidentListItem]
    total: int
