"""Plan-bound imports with a business receipt and retryable Engine finalization."""

import json
import threading
import time
import uuid
from sqlalchemy import text

from app.core.errors import EngineError
from app.storage.business_plan import KINDS, check, conflict, digest, validate
from app.storage.models import bundle_operations, bundle_plans, business_schema_owners, business_migrations

DEFAULT_INCLUDE = dict(schemas=True, seeds=True, samples=False, tasks=True, routes=True, schedules=True)


def stale():
    raise EngineError("BUNDLE_PLAN_STALE", "Refresh the preview", http_status=409)


class PlanCoordinator:
    def __init__(self, service, business):
        self.service, self.business, self.db = service, business, service.db
        self.lock = threading.RLock()

    def options(self, prune, include):
        if include is None:
            include = {}
        if not isinstance(include, dict) or any(
            k not in DEFAULT_INCLUDE or type(v) != bool for k, v in include.items()
        ):
            raise EngineError("INVALID_REQUEST", "Invalid resource selection", http_status=400)
        return dict(prune=prune, include={**DEFAULT_INCLUDE, **include})

    def inputs(self, pid, v, opts, files):
        include = opts["include"]
        docs = {k: [] for k in KINDS}
        hashes = {}
        for path, entry in sorted(files.items()):
            kind = entry["kind"] + "s"
            if kind == "samples" and not include[kind]:
                continue
            item = json.loads(entry["data"])
            hashes[path] = digest(item)
            if kind in docs:
                validate(kind, item)
                docs[kind].append(item)
        for values in docs.values():
            values.sort(key=lambda d: d["key"])
            check(len({d["key"] for d in values}) == len(values))
        schemas = {s["key"] for s in docs["schemas"]}
        for kind in ("migrations", "seeds", "samples"):
            for resource in docs[kind]:
                check(
                    isinstance(resource["schema"], str) and resource["schema"] in schemas,
                    "Missing schema declaration",
                )
        with self.db.read() as conn:
            owners = {
                r["schema_key"]: dict(r)
                for r in conn.execute(
                    business_schema_owners.select().where(business_schema_owners.c.plugin_id == pid)
                ).mappings()
            }
            history = {
                (r["schema_key"], r["from_revision"]): r["digest"]
                for r in conn.execute(
                    business_migrations.select().where(business_migrations.c.plugin_id == pid)
                ).mappings()
            }
        return hashes, (docs, include, owners, history, pid)

    def engine_items(self, pid, v, opts, files, conn=None):
        if conn is None:
            with self.db.read() as reader:
                return self.engine_items(pid, v, opts, files, reader)
        ordinary = self.service._decide(conn, pid, v, opts["prune"], files)
        return [i for i in ordinary["items"] if opts["include"][i["kind"] + "s"]]

    def preview(self, pid, v, opts, actor):
        required = ("plan_changes", "apply_changes", "transaction", "lookup_receipt", "identity")
        if not all(callable(getattr(self.business, name, None)) for name in required):
            raise EngineError("BUSINESS_BUNDLE_UNSUPPORTED", "Missing business plan capability", http_status=409)
        target = self.business.identity(self.service.settings.engine_db_path)
        files = self.service._load_resource_files(pid, v)
        hashes, args = self.inputs(pid, v, opts, files)
        normal = self.engine_items(pid, v, opts, files)
        try:
            with self.business.transaction() as db:
                result = self.business.plan_changes(db, *args)
        except EngineError as exc:
            if exc.code != "BUNDLE_IMPORT_CONFLICT":
                raise
            result = dict(items=[dict(kind="schema", key=pid, action="conflict", reason=exc.message)])
        items = result["items"] + normal
        expires = time.time() + 600
        summary = self.service._summarize(items)
        data = dict(
            bundle=dict(plugin_id=pid, version=v),
            items=items,
            summary=summary,
            expires_at=expires,
            target=target,
            options=opts,
            requires_confirmation=any(i["action"] in ("create", "update", "remove") for i in items),
            counts_by_kind={k: sum(i["kind"] == k for i in items) for k in {i["kind"] for i in items}},
        )
        snap = dict(result=data, hashes=hashes, actor=actor, business=result, normal=normal)
        plan = digest(snap)
        with self.db.transaction() as conn:
            conn.execute(
                bundle_plans.insert().values(
                    plan_id=plan,
                    plugin_id=pid,
                    plugin_version=v,
                    actor=actor,
                    options_json=json.dumps(opts),
                    snapshot_json=json.dumps(snap),
                    expires_at=expires,
                )
            )
        return dict(data, plan_id=plan)

    def apply(self, pid, v, opts, actor, plan, request_id):
        with self.lock:
            with self.db.read() as conn:
                row = (
                    conn.execute(bundle_plans.select().where(bundle_plans.c.plan_id == plan))
                    .mappings()
                    .first()
                )
                prev = (
                    conn.execute(bundle_operations.select().where(bundle_operations.c.plan_id == plan))
                    .mappings()
                    .first()
                )
            if (
                not row
                or (pid, v, actor) != (row["plugin_id"], row["plugin_version"], row["actor"])
                or opts != json.loads(row["options_json"])
            ):
                stale()
            snap = json.loads(row["snapshot_json"])
            data = snap["result"]
            if prev:
                if prev["phase"] == "COMPLETED":
                    return dict(data, operation_id=prev["operation_id"], plan_id=plan)
                if prev["phase"] != "FAILED":
                    return self.retry(prev["operation_id"])
                stale()
            if row["expires_at"] <= time.time() or plan != digest(snap):
                stale()
            if data["summary"]["conflict"]:
                conflict("Resolve preview conflicts")
            files = self.service._load_resource_files(pid, v)
            hashes, args = self.inputs(pid, v, opts, files)
            if (
                hashes != snap["hashes"]
                or self.business.identity(self.service.settings.engine_db_path) != data["target"]
                or self.engine_items(pid, v, opts, files) != snap["normal"]
            ):
                stale()
            if not data["requires_confirmation"]:
                with self.business.transaction() as db:
                    if self.business.plan_changes(db, *args) != snap["business"]:
                        stale()
                return dict(data, plan_id=plan)
            op = uuid.uuid4().hex
            now = time.time()
            with self.db.transaction() as conn:
                if conn.scalar(
                    text("SELECT 1 FROM bundle_operations WHERE phase IN ('PREPARED','RECOVERY_REQUIRED')")
                ):
                    conflict("Pending business import")
                conn.execute(
                    bundle_operations.insert().values(
                        operation_id=op,
                        plan_id=plan,
                        phase="PREPARED",
                        snapshot_json=row["snapshot_json"],
                        actor=actor,
                        created_at=now,
                        updated_at=now,
                    )
                )
            try:
                if not any(i["action"] in ("create", "update") for i in snap["business"]["items"]):
                    return self.finalize(op, plan, snap, request_id, files)
                with self.business.transaction(write=True) as db:
                    if self.business.plan_changes(db, *args) != snap["business"]:
                        stale()
                    if data["requires_confirmation"]:
                        if self.business.apply_changes(db, op, plan, *args) != snap["business"]:
                            stale()
            except EngineError as exc:
                self.mark(op, "FAILED", exc.code)
                raise
            try:
                return self.finalize(op, plan, snap, request_id, files)
            except Exception as exc:
                self.mark(op, "RECOVERY_REQUIRED", "FINALIZE_FAILED")
                raise EngineError(
                    "RECOVERY_REQUIRED",
                    "Import requires recovery",
                    details=[{"operation_id": op}],
                    http_status=503,
                ) from exc

    def mark(self, op, phase, code):
        with self.db.transaction() as conn:
            conn.execute(
                bundle_operations.update()
                .where(bundle_operations.c.operation_id == op)
                .values(phase=phase, failure_code=code, updated_at=time.time())
            )

    def finalize(self, op, plan, snap, request_id=None, files=None):
        data = snap["result"]
        pid, v = data["bundle"]["plugin_id"], data["bundle"]["version"]
        if files is None:
            files = self.service._load_resource_files(pid, v)
            hashes, _ = self.inputs(pid, v, data["options"], files)
            if hashes != snap["hashes"]:
                stale()
        with self.db.transaction() as conn:
            if self.engine_items(pid, v, data["options"], files, conn) != snap["normal"]:
                stale()
            for key, (table, rev, h) in snap["business"]["owners"].items():
                conn.execute(
                    text(
                        "INSERT INTO business_schema_owners VALUES (:p,:k,:t,:v,:h) ON CONFLICT(plugin_id,schema_key) DO UPDATE SET revision=excluded.revision,physical_hash=excluded.physical_hash"
                    ),
                    dict(p=pid, k=key, t=table, v=rev, h=h),
                )
            for key, n, h in snap["business"]["steps"]:
                conn.execute(
                    text("INSERT OR IGNORE INTO business_migrations VALUES (:p,:k,:n,:to,:h,:op)"),
                    dict(p=pid, k=key, n=n, to=n + 1, h=h, op=op),
                )
            self.service._apply_items(
                conn,
                pid,
                v,
                dict(items=snap["normal"], summary=data["summary"]),
                snap["actor"],
                request_id,
                data["requires_confirmation"], files,
            )
            conn.execute(
                bundle_operations.update()
                .where(bundle_operations.c.operation_id == op)
                .values(phase="COMPLETED", failure_code=None, updated_at=time.time())
            )
        return dict(data, plan_id=plan, operation_id=op)

    def get(self, op):
        with self.db.read() as conn:
            r = (
                conn.execute(bundle_operations.select().where(bundle_operations.c.operation_id == op))
                .mappings()
                .first()
            )
        if not r:
            raise EngineError("NOT_FOUND", "No such operation", http_status=404)
        return dict(r)

    def retry(self, op):
        with self.lock:
            row = self.get(op)
            snap = json.loads(row["snapshot_json"])
            data = snap["result"]
            if row["phase"] == "COMPLETED":
                return dict(data, operation_id=op, plan_id=row["plan_id"])
            if row["phase"] == "FAILED":
                stale()
            if self.business.identity(self.service.settings.engine_db_path) != data["target"]:
                conflict("Storage changed")
            try:
                with self.business.transaction() as db:
                    receipt = self.business.lookup_receipt(db, op)
            except EngineError as exc:
                if exc.code == "BUNDLE_IMPORT_CONFLICT" and "Reserved table collision" not in exc.message:
                    # Storage unreadable: keep the operation eligible for reconciliation
                    # instead of treating it as a confirmed absence of the receipt.
                    self.mark(op, "RECOVERY_REQUIRED", "STORAGE_UNAVAILABLE")
                    raise EngineError(
                        "RECOVERY_REQUIRED",
                        "Business store unavailable",
                        details=[{"operation_id": op}],
                        http_status=503,
                    ) from exc
                raise
            if not receipt:
                self.mark(op, "FAILED", "NO_RECEIPT")
                stale()
            if receipt["plan_id"] != row["plan_id"] or receipt["digest"] != digest(snap["business"]):
                self.mark(op, "RECOVERY_REQUIRED", "RECEIPT_MISMATCH")
                conflict("Receipt mismatch")
            return self.finalize(op, row["plan_id"], snap)

    def recover(self):
        with self.db.read() as conn:
            ops = list(
                conn.scalars(
                    text(
                        "SELECT operation_id FROM bundle_operations"
                        " WHERE phase IN ('PREPARED','RECOVERY_REQUIRED') ORDER BY created_at"
                    )
                )
            )
        for op in ops:
            try:
                self.retry(op)
            except Exception:
                if self.get(op)["phase"] == "PREPARED":
                    self.mark(op, "RECOVERY_REQUIRED", "RECONCILE_FAILED")
