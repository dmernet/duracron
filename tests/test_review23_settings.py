import pytest

from app.core.config import Settings


@pytest.mark.parametrize(
    "value",
    [
        "",
        " 60",
        "60 ",
        "6 0",
        "+60",
        "-60",
        "0",
        "000",
        "0x10",
        "60.0",
        "6e1",
        "6_0",
        "\u0666\u0660",
    ],
)
def test_invalid(monkeypatch, value):
    monkeypatch.setenv("ENGINE_STREAM_IDLE_SECONDS", value)
    with pytest.raises(ValueError, match="ENGINE_STREAM_IDLE_SECONDS"):
        Settings.from_env()


def test_all_keys(monkeypatch, settings_factory):
    from app.core.config import STREAM_DEFAULTS

    assert len(STREAM_DEFAULTS) == 12
    for k, v in STREAM_DEFAULTS.items():
        with monkeypatch.context() as m:
            name = "ENGINE_" + k.upper()
            m.setenv(name, "0" + str(v))
            assert Settings.from_env().stream_limits[k] == v
            m.setenv(name, "")
            with pytest.raises(ValueError, match=name):
                Settings.from_env()
            for invalid in (True, 0, "1", 1.5):
                with pytest.raises(ValueError, match=name):
                    settings_factory(stream_limits={k: invalid})
    with pytest.raises(TypeError):
        settings_factory().stream_limits["stream_max_active"] = 1
    for k, v in [
        ("stream_raw_queue_bytes", 65535),
        ("sse_heartbeat_seconds", 60),
        ("stream_max_seconds", 59),
    ]:
        with pytest.raises(ValueError):
            settings_factory(stream_limits={k: v})


@pytest.mark.parametrize("raw", [None, "", "true", "false", "TRUE", "1", " "])
@pytest.mark.parametrize("flag", ["ENGINE_RUN_MIGRATIONS", "ENGINE_SEED_EXAMPLES"])
def test_flags(tmp_path, raw, flag):
    import subprocess
    from pathlib import Path

    stub = tmp_path / "python"
    stub.write_text(
        '#!/bin/sh\necho "$@" >> calls\nif [ "$2" = alembic ]; then exit "${FAIL:-0}"; fi\n'
    )
    stub.chmod(0o700)
    env = {
        "PATH": str(tmp_path),
        "ENGINE_RUN_MIGRATIONS": "true",
        "ENGINE_SEED_EXAMPLES": "true",
    }
    if raw is None:
        del env[flag]
    else:
        env[flag] = raw
    script = Path("scripts/entrypoint.sh").read_text().replace("cd /app", "cd .")
    subprocess.run(["/bin/sh", "-c", script], cwd=tmp_path, env=env, check=True)
    calls = (tmp_path / "calls").read_text()
    assert ("upgrade head" in calls) == (
        env.get("ENGINE_RUN_MIGRATIONS") in (None, "", "true")
    )
    assert ("seed_examples" in calls) == (env.get("ENGINE_SEED_EXAMPLES") == "true")
    assert "uvicorn" in calls
    (tmp_path / "calls").write_text("")
    assert (
        subprocess.run(
            ["/bin/sh", "-c", script],
            cwd=tmp_path,
            env=dict(env, FAIL="7", ENGINE_RUN_MIGRATIONS="true"),
        ).returncode
        == 7
    )
    calls = (tmp_path / "calls").read_text()
    assert "uvicorn" not in calls and "seed_examples" not in calls


def test_engines(settings_factory):
    import json
    from pathlib import Path

    from app.core.errors import EngineError
    from app.engine import Engine
    from app.http_modes import prepare

    task = json.loads(Path("docs/examples/response-kit/stream.json").read_text())
    cfg = task["nodes"][1]["config"]
    cfg["stream_options"] = {"idle_seconds": 70}
    for limit in (40, 80):
        engine = Engine(settings_factory(stream_limits={"stream_idle_seconds": limit}))
        try:
            assert engine.backend.streams.limits is engine.settings.stream_limits
            if limit == 40:
                with pytest.raises(EngineError):
                    engine.task_service.create_task(task)
                with pytest.raises(EngineError):
                    prepare(cfg, engine.settings)
            else:
                engine.plugin_manager.upload_plugin(
                    Path("docs/examples/response-kit/response_kit.zip").read_bytes()
                )
                engine.plugin_manager.enable_plugin("response_kit", "1.1.0")
                engine.task_service.create_task(task)
                engine.task_service.publish("demo_stream", "1.1.0")
                prepare(cfg, engine.settings)
        finally:
            engine.db.dispose()
