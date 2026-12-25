"""Disposable process barriers for D03, R2 and R17. No engine fault hooks."""

import multiprocessing
import signal
from contextlib import contextmanager
from pathlib import Path

import pytest
from conftest import build_settings

from app.engine import Engine


def child(directory, case, pipe):
    from fastapi.testclient import TestClient
    from test_review22 import _stream
    from test_review22_e_plans import _upload

    from app.main import create_app

    engine = Engine(build_settings(directory))

    def pause(value=None):
        pipe.send((case, value))
        pipe.recv()
        raise AssertionError("Unexpected continuation")

    if case.startswith("loop"):
        from support import simple_log_task, edge, start_node, end_node, log_node
        from test_backend_recovery import _submit

        def loop(name):
            return {
                "node_type": "loop",
                "node_id": name,
                "config": {
                    "mode": "while",
                    "condition": "${loop.state.n < 2}",
                    "initial_state": {"n": 0},
                    "update_state": {"n": "${loop.state.n + 1}"},
                    "collect": True,
                    "max_iterations": 2,
                },
            }

        task = simple_log_task(
            "nested",
            settings={"expression_language": "dc1"},
            nodes=[
                start_node(),
                loop("outer"),
                loop("inner"),
                log_node("work"),
                log_node("downstream"),
                end_node(output_mapping={"result": {"$ref": "nodes.outer.output"}}),
            ],
            edges=[
                edge("start", "outer"),
                edge("outer", "inner", "body"),
                edge("inner", "work", "body"),
                edge("work", "inner", target_port="body_return"),
                edge("inner", "outer", "done", "body_return"),
                edge("outer", "downstream", "done"),
                edge("downstream", "end"),
            ],
        )
        rid = _submit(engine, task)
        for _ in range(2):
            job = engine.backend.claim_job("first", 60)
            assert job.node_id == "work"
            (Path(directory) / job.execution_id).touch()
            if _ == 1:
                original = engine.db.transaction

                @contextmanager
                def checkpoint():
                    with original() as c:
                        yield c
                        if case == "loop-before":
                            pause(rid)
                    pause(rid)

                engine.db.transaction = checkpoint
            engine.backend.commit_leaf_success(job, "first", job.lease_version, {})
    elif case.startswith("artifact"):
        service = engine.artifact_service
        aid = service.store("test", b"one")["artifact_id"]
        service.store("other", b"two")
        remove = service.remove_file

        def gated(key):
            if case == "artifact-removed":
                remove(key)
            pause(key)

        service.remove_file = gated
        service.delete_artifact(aid)
    elif case.startswith("stream"):
        _stream(engine, "sse")
        with engine.db.transaction() as c:
            c.exec_driver_sql("UPDATE stream_sessions SET last_data_at=0")
        original = engine.db.transaction

        @contextmanager
        def tx():
            with original() as c:
                yield c
                if case == "stream-before":
                    pause()
            pause()

        engine.db.transaction = tx
        engine.backend.streams.sweep()
    else:
        with TestClient(create_app(settings=engine.settings, engine=engine)) as client:
            url, preview = _upload(
                client, rows=[{"id": 1, "label": "one"}], include_task=True
            )
            plans = engine.bundle_service.plans
            if case.startswith("business"):
                original = plans.business.transaction

                @contextmanager
                def business(write=False):
                    with original(write=write) as db:
                        yield db
                        if write and case == "business-before":
                            pause()
                    if write:
                        pause()

                plans.business.transaction = business
            else:
                finalize = plans.finalize

                def wrapped(*args, **kwargs):
                    original = plans.db.transaction

                    @contextmanager
                    def metadata():
                        with original() as c:
                            yield c
                            if case == "metadata-before":
                                pause()
                        pause()

                    plans.db.transaction = metadata
                    return finalize(*args, **kwargs)

                plans.finalize = wrapped
            client.post(
                url + "apply", json={"plan_id": preview["plan_id"]}
            ).raise_for_status()


@pytest.mark.parametrize(
    "case",
    [
        "loop-before",
        "loop-after",
        "artifact-intent",
        "artifact-removed",
        "stream-before",
        "stream-after",
        "business-before",
        "business-after",
        "metadata-before",
        "metadata-after",
    ],
)
def test_commit_barrier(tmp_path, case):
    from test_review22_e_plans import _business_rows, _ops

    ctx = multiprocessing.get_context("spawn")
    parent, send = ctx.Pipe()
    proc = ctx.Process(target=child, args=(str(tmp_path), case, send))
    proc.start()
    send.close()
    try:
        assert parent.poll(30)
        marker, value = parent.recv()
        assert marker == case
    finally:
        if proc.is_alive():
            proc.kill()
        proc.join(10)
        parent.close()
    assert proc.exitcode == -signal.SIGKILL
    print(case, proc.exitcode)
    for restart in range(2):
        engine = Engine(build_settings(str(tmp_path)))
        try:
            if case.startswith("loop"):
                if restart == 0:
                    if case == "loop-before":
                        with engine.db.transaction() as c:
                            c.exec_driver_sql(
                                "UPDATE execution_jobs SET locked_until=0 WHERE status='running'"
                            )
                    engine.backend.recover_run(value)
                    for _ in range(5):
                        job = engine.backend.claim_job("second", 60)
                        if not job:
                            break
                        (tmp_path / job.execution_id).touch()
                        engine.backend.commit_leaf_success(
                            job, "second", job.lease_version, {}
                        )
                run = engine.run_service.get_run(value)
                assert run["status"] == "success"
                result = run["output"]["result"]
                assert result["count"] == 2 and result["state"] == {"n": 2}
                for iteration in result["iterations"]:
                    inner = iteration["nodes"]["inner"]["output"]
                    assert inner["count"] == 2 and inner["state"] == {"n": 2}
                with engine.db.read() as c:
                    rows = c.exec_driver_sql(
                        "SELECT node_id,execution_id,status FROM execution_jobs"
                    ).all()
                    assert (
                        sorted(row[0] for row in rows) == ["downstream"] + ["work"] * 4
                    )
                    assert all(
                        row[2] == "completed" and (tmp_path / row[1]).exists()
                        for row in rows
                    )
                    assert len([p for p in tmp_path.iterdir() if p.is_file()]) == 5
            elif case.startswith("artifact"):
                service = engine.artifact_service
                path = Path(service._file_path(value))
                if not restart:
                    assert path.exists() == (case == "artifact-intent")
                assert service.sweep() == int(not restart)
                assert not path.exists()
                with engine.db.read() as c:
                    assert (
                        c.exec_driver_sql(
                            "SELECT count(*) FROM artifact_unlinks"
                        ).scalar()
                        == 0
                    )
                    assert (
                        c.exec_driver_sql(
                            "SELECT count(*) FROM management_audit WHERE action='ARTIFACT_DELETE'"
                        ).scalar()
                        == 1
                    )
                    other = c.exec_driver_sql(
                        "SELECT artifact_id FROM artifacts"
                    ).scalar_one()
                    assert Path(service._file_path(other)).read_bytes() == b"two"
            elif case.startswith("stream"):
                engine.backend.streams.sweep()
                before = case == "stream-before"
                with engine.db.read() as c:
                    assert c.exec_driver_sql(
                        "SELECT status FROM runs"
                    ).scalar_one() == ("interrupted" if before else "failed")
                    assert c.exec_driver_sql(
                        "SELECT state FROM stream_sessions"
                    ).scalar_one() == ("INTERRUPTED" if before else "TIMED_OUT")
                    assert c.exec_driver_sql(
                        "SELECT status,locked_by,locked_until FROM execution_jobs"
                    ).one() == ("cancelled", None, None)
                    assert c.exec_driver_sql(
                        "SELECT status FROM node_executions WHERE node_id='log1'"
                    ).scalar_one() == ("interrupted" if before else "timeout")
                    assert (
                        c.exec_driver_sql(
                            "SELECT count(*) FROM execution_events WHERE event_type IN ('RUN_FAILED','RUN_INTERRUPTED')"
                        ).scalar()
                        == 1
                    )
                    assert (
                        c.exec_driver_sql(
                            "SELECT count(*) FROM stream_events WHERE event_name='stream_error'"
                        ).scalar()
                        == 1
                    )
                    assert (
                        c.exec_driver_sql(
                            "SELECT count(*) FROM notification_deliveries"
                        ).scalar()
                        == 0
                    )
            else:
                engine.bundle_service.plans.recover()
                ops = _ops(engine)
                applied = case != "business-before"
                assert ops["imports"] == ops["audits"] == int(applied)
                assert len(ops["ops"]) == 1
                assert ops["ops"][0]["phase"] == ("COMPLETED" if applied else "FAILED")
                if applied:
                    assert _business_rows(engine, "SELECT id,label FROM orders") == [
                        (1, "one")
                    ]
                    assert _business_rows(
                        engine, "SELECT count(*) FROM dc_bundle_receipts"
                    ) == [(1,)]
                else:
                    assert not _business_rows(
                        engine,
                        "SELECT name FROM sqlite_master WHERE name IN ('orders','dc_bundle_receipts')",
                    )
        finally:
            engine.db.dispose()
