"""All guards run under the caller's BEGIN IMMEDIATE, through commit."""
from sqlalchemy import text


class SQLiteJobLeaseStore:
    def claim_tx(self, conn, worker_id, now, lease_seconds):
        row = conn.execute(
            text(
                "SELECT j.* FROM execution_jobs j JOIN runs r ON r.run_id = j.run_id"
                " WHERE j.status = 'pending' AND j.available_at <= :now"
                " AND r.status IN ('pending', 'running', 'waiting')"
                " AND r.cancel_requested=0 AND (r.run_timeout_at IS NULL OR r.run_timeout_at > :now)"
                " ORDER BY j.available_at ASC, j.created_at ASC LIMIT 1"
            ),
            {"now": now},
        ).fetchone()
        if row is None:
            return None
        j = dict(row._mapping)
        new_lease = int(j["lease_version"]) + 1
        new_attempts = int(j["attempts"]) + 1
        locked_until = now + float(lease_seconds)
        res = conn.execute(
            text(
                "UPDATE execution_jobs SET status = 'running', locked_by = :w, locked_until = :until,"
                " lease_version = :lv, attempts = :att, updated_at = :now"
                " WHERE job_id = :jid AND status = 'pending' AND lease_version = :old"
            ),
            {"old": j["lease_version"], "w": worker_id, "until": locked_until, "lv": new_lease, "att": new_attempts,
             "now": now, "jid": j["job_id"]},
        )
        if not res.rowcount:
            return None
        j.update(status="running", locked_by=worker_id, locked_until=locked_until,
                 lease_version=new_lease, attempts=new_attempts, updated_at=now)
        return j

    def renew_tx(self, conn, job_id, worker_id, lease_version, now, lease_seconds):
        res = conn.execute(
            text(
                "UPDATE execution_jobs SET locked_until = :until, updated_at = :now"
                " WHERE job_id = :jid AND status = 'running' AND locked_by = :w AND lease_version = :lv AND locked_until > :now"
            ),
            {"until": now + float(lease_seconds), "now": now, "jid": job_id,
             "w": worker_id, "lv": int(lease_version)},
        )
        return bool(res.rowcount)

    def guard_commit_tx(self, conn, job, worker_id, version, now):
        row = conn.execute(text("SELECT * FROM execution_jobs WHERE job_id=:id"),
                           {"id": job.job_id}).mappings().first()
        if not row or (row.run_id, row.execution_id, row.node_id) != (
                job.run_id, job.execution_id, job.node_id):
            return "lost", None
        if row.status in ("completed", "failed"):
            return "already_terminal", dict(row)
        if (row.status == "running" and row.locked_by == worker_id
                and row.lease_version == version and (row.locked_until or 0) > now):
            return "owned", dict(row)
        return "lost", dict(row)

    def guard_expired_tx(self, conn, job_id, observed_version, now):
        row = conn.execute(text(
            "SELECT * FROM execution_jobs WHERE job_id=:id AND status='running' "
            "AND lease_version=:version AND (locked_until IS NULL OR locked_until<=:now)"
        ), {"id": job_id, "version": observed_version, "now": now}).mappings().first()
        return dict(row) if row else None
