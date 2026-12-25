"""Durable SSE log and bounded instance-local raw channels."""

import asyncio
import hashlib
import json
import os
import re
import secrets
import threading
import time
from collections import deque

from sqlalchemy import text
from starlette.responses import Response, StreamingResponse

from app.core.errors import EngineError
from app.methods.base import MethodBusinessError
from app.storage.models import stream_events, stream_sessions

LIVE = ("stream", "sse")
DEFAULTS = dict(
    stream_max_active=32,
    stream_max_subscribers=64,
    stream_max_chunk_bytes=65536,
    stream_raw_queue_bytes=262144,
    stream_send_timeout_seconds=10,
    stream_idle_seconds=60,
    stream_max_seconds=600,
    stream_max_bytes=16777216,
    sse_heartbeat_seconds=15,
    sse_max_events=10000,
    sse_retention_seconds=900,
    sse_store_max_bytes=268435456,
)


def options(mode, values, limits=DEFAULTS):
    base = dict(idle_seconds=limits["stream_idle_seconds"], max_seconds=limits["stream_max_seconds"])
    if mode == "sse":
        base["heartbeat_seconds"] = limits["sse_heartbeat_seconds"]
    if not isinstance(values, dict) or any(
        type(v) is not int or not 0 < v <= base.get(k, 0) for k, v in values.items()
    ):
        raise EngineError("RESPONSE_CONFIG_INVALID", "Invalid stream options")
    base.update(values)
    if not base.get("heartbeat_seconds", 0) < base["idle_seconds"] <= base["max_seconds"]:
        raise EngineError("RESPONSE_CONFIG_INVALID", "Invalid heartbeat or deadlines")
    return base


def frame(seq, event, data):
    return f"id: {seq}\nevent: {event}\ndata: {data}\n\n".encode()


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def session(conn, sid):
    return (
        conn.execute(text("SELECT * FROM stream_sessions WHERE stream_id=:s"), {"s": sid}).mappings().first()
    )


class RawQueue(deque):
    def __init__(self):
        super().__init__()
        self.ready = 0
        self.reserved = 0
        self.producer = threading.Lock()


class StreamService:
    def __init__(self, db, expire_tx):
        self.expire_tx = expire_tx
        self.db = db
        self.epoch = secrets.token_hex(16)
        self.attached = {}
        self.queues = {}
        self.lock = threading.RLock()
        self.limits = {k: int(os.getenv("ENGINE_" + k.upper(), v)) for k, v in DEFAULTS.items()}
        if (
            min(self.limits.values()) < 1
            or self.limits["stream_raw_queue_bytes"] < self.limits["stream_max_chunk_bytes"]
        ):
            raise ValueError("Invalid stream limits")
        options("sse", {}, self.limits)
        self.accepting = True

    def open(self, conn, run, out, now):
        mode = out["body_mode"]
        opts = options(mode, out["meta"]["options"], self.limits)
        if (
            not self.accepting
            or conn.scalar(text("SELECT count(*) FROM stream_sessions WHERE state='OPEN'"))
            >= self.limits["stream_max_active"]
        ):
            raise EngineError("STREAM_CAPACITY", "No stream slots")
        sid = secrets.token_hex(20)
        if mode == "sse":
            self.check_budget(conn, 1024)
        conn.execute(
            stream_sessions.insert().values(
                stream_id=sid,
                run_id=run["run_id"],
                route_id=run["trigger_ref"],
                state="OPEN",
                mode=mode,
                options_json=json.dumps(opts),
                owner_epoch=self.epoch,
                opened_at=now,
                last_data_at=now,
            )
        )
        out["meta"] = dict(stream_id=sid, options=opts)

    def check_budget(self, conn, extra):
        size = conn.scalar(text("SELECT retained FROM stream_budget WHERE id=1")) or 0
        count = conn.scalar(text("SELECT count(*) FROM stream_sessions WHERE mode='sse' AND state='OPEN'"))
        if size + count * 1024 + extra > self.limits["sse_store_max_bytes"]:
            raise EngineError("STREAM_CAPACITY", "SSE store full")

    def finish(self, conn, rid, state, now, code=None):
        row = (
            conn.execute(text("SELECT * FROM stream_sessions WHERE run_id=:r AND state='OPEN'"), {"r": rid})
            .mappings()
            .first()
        )
        if not row:
            return
        sid = row["stream_id"]
        seq = row["last_seq"]
        if row["mode"] == "sse":
            seq += 1
            event = "stream_error" if code else "done"
            data = json.dumps(
                {"status": state.lower(), "code": code} if code else {"status": "success"},
                separators=(",", ":"),
            )
            conn.execute(
                stream_events.insert().values(
                    stream_id=sid,
                    seq=seq,
                    event_name=event,
                    data_json=data,
                    wire_bytes=len(frame(seq, event, data)),
                    created_at=now,
                )
            )
        conn.execute(
            stream_sessions.update()
            .where(stream_sessions.c.stream_id == sid)
            .values(
                state=state,
                error_code=code,
                closed_at=now,
                expires_at=now + self.limits["sse_retention_seconds"],
                last_seq=seq,
            )
        )

    def metadata(self, sid):
        with self.db.read() as conn:
            return session(conn, sid)

    def read(self, sid, cursor=0):
        with self.db.read() as conn:
            row = session(conn, sid)
            rows = (
                conn.execute(
                    text(
                        "SELECT seq,event_name,data_json FROM stream_events WHERE stream_id=:s AND seq>:i ORDER BY seq LIMIT 100"
                    ),
                    {"s": sid, "i": cursor},
                ).all()
                if row and row["mode"] == "sse"
                else []
            )
            return row, rows

    def _release(self, sid, owner):
        with self.lock:
            if self.attached.get(sid) is owner:
                del self.attached[sid]
                self.queues.pop(sid, None)

    def claim(self, sid, token, cursor, owner=None):
        owner = owner or object()
        try:
            return self._claim(sid, token, cursor, owner)
        except BaseException:
            self._release(sid, owner)
            raise

    def _claim(self, sid, token, cursor, owner):
        with self.db.transaction() as conn:
            row = session(conn, sid)
            if not row:
                return 404
            if token is not None:
                if row["mode"] != "sse" or not secrets.compare_digest(
                    digest(token), row["resume_token_hash"] or ""
                ):
                    return 404
                if row["expires_at"] and row["expires_at"] <= time.time():
                    return 410
                if cursor > row["last_seq"]:
                    return 409
                if cursor == row["last_seq"] and row["state"] != "OPEN":
                    return 204
            elif row["resume_token_hash"]:
                return 409
            with self.lock:
                if sid in self.attached:
                    return 409
                if len(self.attached) >= self.limits["stream_max_subscribers"]:
                    return 503
                self.attached[sid] = owner
            if token is None:
                token = secrets.token_urlsafe(32) if row["mode"] == "sse" else ""
                conn.execute(
                    text("UPDATE stream_sessions SET resume_token_hash=:h WHERE stream_id=:s"),
                    {"h": digest(token), "s": sid},
                )
            return row, token

    async def attach(self, engine, sid, token=None, cursor=0):
        owner = object()
        task = asyncio.create_task(asyncio.to_thread(self.claim, sid, token, cursor, owner))
        try:
            result = await asyncio.shield(task)
            return await self._response(engine, sid, token, cursor, result, owner)
        except BaseException:
            if task.done():
                self._release(sid, owner)
            else:
                def cleanup(done):
                    if not done.cancelled():
                        done.exception()
                    self._release(sid, owner)
                task.add_done_callback(cleanup)
            raise

    async def _response(self, engine, sid, token, cursor, result, owner):
        if isinstance(result, int):
            return Response(
                {409: "STREAM_ALREADY_ATTACHED", 410: "STREAM_EXPIRED", 503: "STREAM_CAPACITY"}.get(
                    result, ""
                ),
                result,
            )
        row, capability = result
        sse = row["mode"] == "sse"
        headers = {
            "Cache-Control": "no-store, no-transform",
            "X-Accel-Buffering": "no",
            "X-DuraCron-Stream-Mode": row["mode"],
        }
        if sse and token is None:
            headers.update({"X-DuraCron-Stream-ID": sid, "X-DuraCron-Resume-Token": capability})
        desc = await asyncio.to_thread(engine.backend.get_response, row["run_id"])
        headers.update(desc["headers"])

        async def chunks():
            nonlocal cursor
            beat = time.monotonic()
            if sse:
                yield b": open\n\n"
            while True:
                current, events = await asyncio.to_thread(self.read, sid, cursor)
                if sse:
                    for seq, event, data in events:
                        yield frame(seq, event, data)
                        beat, cursor = time.monotonic(), seq
                    if events:
                        continue
                    if current["state"] != "OPEN":
                        return
                    if time.monotonic() - beat >= json.loads(current["options_json"])["heartbeat_seconds"]:
                        yield b": keep-alive\n\n"
                        beat = time.monotonic()
                else:
                    with self.lock:
                        queue = self.queues.setdefault(sid, RawQueue())
                        chunk = queue[0] if queue else None
                        pending = queue.reserved
                    if chunk:
                        yield chunk
                        with self.lock:
                            queue.ready -= len(queue.popleft())
                        continue
                    if pending:
                        await asyncio.sleep(0.025)
                        continue
                    if current["state"] == "COMPLETED":
                        return
                    if current["state"] != "OPEN":
                        raise RuntimeError("Raw stream interrupted")
                await asyncio.sleep(0.025)

        service = self

        class Live(StreamingResponse):
            async def __call__(self, scope, receive, send):
                async def bounded(message):
                    await asyncio.wait_for(send(message), service.limits["stream_send_timeout_seconds"])

                try:
                    await super().__call__(scope, receive, bounded)
                finally:
                    service._release(sid, owner)
                    if not sse:
                        try:
                            await asyncio.to_thread(engine.backend.cancel_run, row["run_id"])
                        except EngineError:
                            pass

        return Live(chunks(), headers=headers)

    def active(self):
        with self.db.read() as conn:
            return conn.scalar(text("SELECT count(*) FROM stream_sessions WHERE state='OPEN'"))

    async def drain(self):
        self.accepting = False
        deadline = time.monotonic() + 10
        while await asyncio.to_thread(self.active) and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        await asyncio.to_thread(self.sweep, True)

    def sweep(self, interrupt=False):
        with self.db.read() as conn:
            # Active sessions are bounded by stream_max_active.
            candidates = conn.execute(text(
                "SELECT stream_id, owner_epoch FROM stream_sessions WHERE state='OPEN'")).all()
        for sid, epoch in candidates:
            with self.db.transaction() as conn:
                row = session(conn, sid)
                if not row or row["state"] != "OPEN" or row["owner_epoch"] != epoch:
                    continue
                now = time.time()
                opts = json.loads(row["options_json"])
                reason = None
                if interrupt or row["owner_epoch"] != self.epoch:
                    reason = "STREAM_INTERRUPTED"
                elif now - row["opened_at"] >= opts["max_seconds"]:
                    reason = "STREAM_DEADLINE"
                elif now - row["last_data_at"] >= opts["idle_seconds"]:
                    reason = "STREAM_IDLE_TIMEOUT"
                elif (
                    row["mode"] == "stream"
                    and not row["resume_token_hash"]
                    and now - row["opened_at"] >= self.limits["stream_send_timeout_seconds"]
                ):
                    reason = "STREAM_BACKPRESSURE_TIMEOUT"
                if reason:
                    self.expire_tx(conn, row["run_id"], reason, now)
            if reason:
                with self.lock:
                    self.queues.pop(sid, None)
        with self.db.transaction() as conn:
            expired = conn.scalars(text(
                "SELECT stream_id FROM stream_sessions WHERE expires_at<=:n AND state!='OPEN'"
                " AND payload_purged_at IS NULL ORDER BY expires_at, stream_id LIMIT :limit"),
                {"n": time.time(), "limit": 100 + self.limits["stream_max_subscribers"]}).all()
            with self.lock:
                batch = [{"s": sid, "now": time.time()} for sid in expired if sid not in self.attached][:100]
            if batch:
                conn.execute(text("DELETE FROM stream_events WHERE stream_id=:s"), batch)
                conn.execute(text("UPDATE stream_sessions SET payload_purged_at=:now WHERE stream_id=:s"), batch)


class Writer:
    def __init__(self, service, job, cancel, redaction):
        self.service = service
        self.job = job
        self.cancel = cancel
        self.redaction = redaction
        self.mode = job.run["response_body_mode"]
        self.sid = job.run["response_meta"]["stream_id"]
        self.closed = False
        if self.mode == "stream":
            with service.lock:
                self.queue = service.queues.setdefault(self.sid, RawQueue())

    def is_cancelled(self):
        return self.cancel.is_set() or self.closed

    async def write(self, chunk):
        if self.mode != "stream" or not isinstance(chunk, (bytes, str)) or not chunk:
            raise MethodBusinessError("STREAM_VALUE_INVALID", "Expected raw bytes or text")
        await self.send(None, chunk.encode() if isinstance(chunk, str) else chunk)

    async def emit(self, event, data):
        if (
            self.mode != "sse"
            or not re.fullmatch("[a-z][a-z0-9_.-]{0,63}", event)
            or event in ("done", "stream_error")
        ):
            raise MethodBusinessError("STREAM_VALUE_INVALID", "Invalid event")
        await self.send(event, json.dumps(data, allow_nan=False, ensure_ascii=False, separators=(",", ":")))

    async def send(self, event, data):
        deadline = time.monotonic() + self.service.limits["stream_send_timeout_seconds"]
        while not await asyncio.to_thread(self.append, event, data):
            if time.monotonic() >= deadline:
                raise MethodBusinessError("STREAM_BACKPRESSURE_TIMEOUT", "Slow consumer")
            await asyncio.sleep(0.02)

    def append(self, event, data):
        if event:
            return self._persist(event, data)
        svc, sid = self.service, self.sid
        if len(data) > svc.limits["stream_max_chunk_bytes"]:
            raise MethodBusinessError("STREAM_LIMIT_EXCEEDED", "Output limit")
        queue = self.queue
        with queue.producer:
            with svc.lock:
                if svc.queues.get(sid) is not queue:
                    raise MethodBusinessError("STREAM_INTERRUPTED", "Closed queue")
                if queue.ready + len(data) > svc.limits["stream_raw_queue_bytes"]:
                    return False
                queue.reserved = len(data)
            committed = False
            try:
                committed = self._persist(event, data)
                return committed
            finally:
                with svc.lock:
                    queue.reserved = 0
                    if committed and svc.queues.get(sid) is queue:
                        queue.append(data)
                        queue.ready += len(data)

    def _persist(self, event, data):
        job, svc, sid = self.job, self.service, self.sid
        with svc.db.transaction() as conn:
            row = session(conn, sid)
            now = time.time()
            owned = conn.scalar(
                text(
                    "SELECT 1 FROM execution_jobs WHERE job_id=:j AND run_id=:r AND status='running' AND locked_by=:worker AND lease_version=:v AND attempts=:a AND locked_until>:t"
                ),
                dict(j=job.job_id, r=job.run_id, v=job.lease_version, a=job.attempts, worker=job.worker_id, t=now),
            )
            if self.is_cancelled() or not owned or row["state"] != "OPEN" or row["owner_epoch"] != svc.epoch:
                raise MethodBusinessError("STREAM_INTERRUPTED", "Closed writer")
            opts = json.loads(row["options_json"])
            if now >= row["opened_at"] + opts["max_seconds"] or now >= row["last_data_at"] + opts["idle_seconds"]:
                raise MethodBusinessError("STREAM_INTERRUPTED", "Stream deadline elapsed")
            seq = row["last_seq"] + int(bool(event))
            chunk = frame(seq, event, data) if event else data
            if any(t and t.encode() in chunk for t in self.redaction):
                raise MethodBusinessError("STREAM_VALUE_INVALID", "Sensitive data")
            limits = svc.limits
            if (
                len(chunk) > limits["stream_max_chunk_bytes"]
                or row["byte_count"] + len(chunk) > limits["stream_max_bytes"]
                or event
                and seq > limits["sse_max_events"]
            ):
                raise MethodBusinessError("STREAM_LIMIT_EXCEEDED", "Output limit")
            if event:
                svc.check_budget(conn, len(chunk))
                conn.execute(
                    stream_events.insert().values(
                        stream_id=sid,
                        seq=seq,
                        event_name=event,
                        data_json=data,
                        wire_bytes=len(chunk),
                        created_at=now,
                    )
                )
            conn.execute(
                text(
                    "UPDATE stream_sessions SET last_seq=:i,event_count=:i,byte_count=byte_count+:n,last_data_at=:t WHERE stream_id=:s"
                ),
                dict(i=seq, n=len(chunk), t=now, s=sid),
            )
            return True
