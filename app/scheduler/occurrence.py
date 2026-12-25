"""Compare and advance a selected occurrence on the admission connection."""
from dataclasses import dataclass

from sqlalchemy import text

from app.core.utils import json_dumps
from app.runtime import QUEUE_PAUSED, SCHEDULER_PAUSED, get_flag_tx


@dataclass(frozen=True)
class Occurrence:
    schedule_id: str
    revision: int
    due: float
    fire: float | None
    following: float
    observed_at: float

    def advance(self, conn, *, require_pause=False):
        if get_flag_tx(conn, SCHEDULER_PAUSED):
            return "scheduler_paused"
        paused = get_flag_tx(conn, QUEUE_PAUSED)
        if require_pause and not paused:
            return "stale"
        args = {"sid": self.schedule_id, "due": self.due, "rev": self.revision,
                "following": self.following, "now": self.observed_at, "paused": paused}
        result = conn.execute(text(
            "UPDATE schedules SET next_fire_at=:following, updated_at=:now,"
            " last_fire_at=CASE WHEN :paused THEN last_fire_at ELSE :now END"
            " WHERE schedule_id=:sid AND enabled=1 AND revision=:rev AND next_fire_at=:due"), args)
        if not result.rowcount:
            return "stale"
        if paused:
            conn.execute(text(
                "INSERT INTO scheduler_events(schedule_id,event_type,detail_json,created_at)"
                " VALUES (:sid,'SCHEDULE_SKIPPED_QUEUE_PAUSED',:detail,:now)"),
                {**args, "detail": json_dumps({"scheduled_fire_at": int(self.due)})})
            return "queue_paused"
        return None
