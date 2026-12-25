"""Read waiting leaves and control scopes from the same durable snapshot."""
from sqlalchemy import bindparam, text
from app.core.utils import ts_to_iso
from app.execution.builtin.checkpoints import decode


def waiting_for(conn, run_ids):
    entries = {rid: [] for rid in run_ids}
    if not entries:
        return entries

    def rows(sql):
        return conn.execute(text(sql).bindparams(bindparam("ids", expanding=True)), {"ids": list(entries)})

    for rid, node, kind, signal, deadline in rows(
        "SELECT run_id,node_id,wait_kind,wait_signal_name,wait_deadline_at FROM node_executions"
        " WHERE run_id IN :ids AND status='waiting' AND wait_kind IS NOT NULL"
    ):
        entries[rid].append(dict(kind=kind, node_id=node, signal_name=signal, deadline_at=ts_to_iso(deadline)))
    for rid, raw in rows(
        "SELECT c.run_id,c.execution_state_json FROM execution_checkpoints c"
        " JOIN runs r ON r.run_id=c.run_id WHERE r.status IN ('waiting','running') AND c.run_id IN :ids"
        " AND c.checkpoint_version=(SELECT max(checkpoint_version) FROM execution_checkpoints"
        " WHERE run_id=c.run_id)"
    ):
        for scope in (decode(raw) or {}).get("scopes", {}).values():
            if scope.get("type") == "subflow" and scope.get("status") == "waiting":
                entries[rid].append(dict(kind="subflow", node_id=scope.get("node_id"),
                                         signal_name=None, deadline_at=None))
    for group in entries.values():
        group.sort(key=lambda e: (e["node_id"] is None, e["node_id"] or "", e["kind"],
                                  e["signal_name"] is None, e["signal_name"] or ""))
    return entries
