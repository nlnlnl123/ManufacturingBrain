from datetime import datetime, timezone

from backend.repository.incidents import _status_from_records


def test_status_resolved_when_maintenance_completed():
    maintenances = [{"status": "completed", "completed_at": datetime.now(timezone.utc)}]
    assert _status_from_records([], maintenances) == "resolved"


def test_status_in_progress_when_open_workorder():
    workorders = [{"status": "open"}]
    assert _status_from_records(workorders, []) == "in_progress"


def test_status_open_when_cancelled_workorder():
    workorders = [{"status": "cancelled"}]
    assert _status_from_records(workorders, []) == "open"
