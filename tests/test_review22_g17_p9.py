"""Boundary tests for script methods (G17) and template rendering (P9)."""
from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from collections import Counter

import pytest

from app.methods.base import (
    MethodBusinessError,
    MethodCancelled,
    MethodContext,
    MethodExecutionError,
)
from app.methods.builtin import core_methods
from app.methods.builtin.core_methods import (
    PythonEvalMethod,
    PythonExecMethod,
    ShellExecMethod,
    TemplateRenderMethod,
)


def run(coro):
    return asyncio.run(coro)


def context(settings, **overrides) -> MethodContext:
    values = dict(run_id="run_"+"a"*32, node_id="node_tests", execution_id="exec_tests")
    values.update(overrides)
    from app.core.workdirs import Workdirs
    settings.ensure_dirs()
    return MethodContext(**values, work_scope=Workdirs(settings,None).issue((values["run_id"],)))


def test_python_optional_required_and_explicit_null_results(settings_factory):
    settings = settings_factory()
    ctx = context(settings)
    out = run(PythonExecMethod(settings).execute(ctx, {"code": "value = 5"}))
    assert out["result"] is None and out["exit_code"] == 0
    out = run(PythonEvalMethod(settings).execute(ctx, {"code": "result = None"}))
    assert out["result"] is None and out["exit_code"] == 0
    out = run(PythonEvalMethod(settings).execute(ctx, {"code": "result = {'ok': True}"}))
    assert out["result"] == {"ok": True}
    with pytest.raises(MethodExecutionError) as error:
        run(PythonEvalMethod(settings).execute(ctx, {"code": "value = 5"}))
    assert error.value.code == "SCRIPT_FAILED"
    with pytest.raises(MethodExecutionError) as error:
        run(PythonEvalMethod(settings).execute(ctx, {"code": "result = 1 / 0"}))
    assert error.value.code == "SCRIPT_FAILED"


def test_shell_string_and_argv_forms(settings_factory):
    settings = settings_factory()
    ctx = context(settings)
    out = run(ShellExecMethod(settings).execute(ctx, {"command": "printf hi"}))
    assert out["exit_code"] == 0 and out["stdout"] == "hi"
    out = run(ShellExecMethod(settings).execute(ctx, {
        "command": [sys.executable, "-c", "print('argv')"], "stdin": "",
    }))
    assert out["exit_code"] == 0 and out["stdout"].strip() == "argv"
    with pytest.raises(MethodBusinessError) as error:
        run(ShellExecMethod(settings).execute(ctx, {"command": "exit 7"}))
    assert error.value.code == "SHELL_FAILED"
    out = run(ShellExecMethod(settings).execute(ctx, {"command": "exit 7", "allow_nonzero": True}))
    assert out["exit_code"] == 7 and out["timed_out"] is False


def test_shell_cwd_validation_before_spawn(settings_factory):
    settings = settings_factory()
    ctx = context(settings)
    for cwd in ("../escape", "missing"):
        with pytest.raises(MethodBusinessError) as error:
            run(ShellExecMethod(settings).execute(ctx, {"command": "true", "cwd": cwd}))
        assert error.value.code == "SHELL_FAILED"


def test_script_capture_boundary_matrix(settings_factory):
    settings = settings_factory()
    ctx = context(settings)
    settings.script_output_max_bytes = 4
    for payload, kept, truncated in (
        ("", "", False),
        ("abc", "abc", False),
        ("abcd", "abcd", False),
        ("abcde", "abcd", True),
    ):
        out = run(PythonExecMethod(settings).execute(
            ctx, {"code": f"print({payload!r}, end='')"}))
        assert out["stdout"] == kept, payload
        assert out["stdout_truncated"] is truncated, payload
        assert out["stderr_truncated"] is False, payload
    settings.script_output_max_bytes = 3
    out = run(PythonExecMethod(settings).execute(
        ctx, {"code": "print('éé', end='')"}))
    assert out["stdout"] == "é\ufffd"
    assert out["stdout_truncated"] is True


def test_simultaneous_large_stdin_stdout_stderr(settings_factory):
    settings = settings_factory()
    settings.script_output_max_bytes = 1024
    ctx = context(settings)
    code = (
        "import sys\n"
        "data = sys.stdin.buffer.read()\n"
        "assert len(data) == 300000\n"
        "sys.stdout.buffer.write(b'x' * 200000)\n"
        "sys.stderr.buffer.write(b'y' * 200000)\n"
    )
    out = run(ShellExecMethod(settings).execute(ctx, {
        "command": [sys.executable, "-c", code],
        "stdin": "z" * 300000,
    }))
    assert out["exit_code"] == 0
    assert out["stdout"] == "x" * 1024 and out["stderr"] == "y" * 1024
    assert out["stdout_truncated"] and out["stderr_truncated"]


def test_script_environment_is_fresh_per_invocation(settings_factory, monkeypatch):
    settings = settings_factory()
    monkeypatch.setenv("DURACRON_UNLISTED_SENTINEL", "private")
    ctx = context(settings)
    code = (
        "import os\n"
        "print(os.environ.get('DURACRON_UNLISTED_SENTINEL', 'missing'),"
        " os.environ.get('OVERRIDE', ''), end='')"
    )
    out = run(PythonExecMethod(settings).execute(ctx, {"code": code, "env": {"OVERRIDE": "one"}}))
    assert out["stdout"] == "missing one"
    out = run(PythonExecMethod(settings).execute(ctx, {"code": code, "env": {"OVERRIDE": "two"}}))
    assert out["stdout"] == "missing two"
    out = run(PythonExecMethod(settings).execute(ctx, {"code": code}))
    assert out["stdout"] == "missing "
    with pytest.raises(MethodBusinessError) as error:
        run(PythonExecMethod(settings).execute(ctx, {"code": code, "env": {"1BAD": "x"}}))
    assert error.value.code == "METHOD_INPUT_INVALID"


def test_script_unavailable_before_spawn(settings_factory, tmp_path):
    settings = settings_factory(python_executable=str(tmp_path / "missing-python"))
    ctx = context(settings)
    with pytest.raises(MethodExecutionError) as error:
        run(PythonEvalMethod(settings).execute(ctx, {"code": "result = 1"}))
    assert error.value.code == "SCRIPT_UNAVAILABLE"
    with pytest.raises(MethodExecutionError) as error:
        run(ShellExecMethod(settings).execute(ctx, {"command": [str(tmp_path / "missing-bin")]}))
    assert error.value.code == "SCRIPT_UNAVAILABLE"


def test_script_timeout_kills_descendant_group(settings_factory, tmp_path):
    settings = settings_factory()
    ctx = context(settings)
    pid_file = tmp_path / "child.pid"
    started = time.monotonic()
    with pytest.raises(MethodExecutionError) as error:
        run(ShellExecMethod(settings).execute(ctx, {
            "command": f"sleep 30 & echo $! > {pid_file}; wait",
            "timeout_seconds": 1,
        }))
    assert error.value.code == "SCRIPT_TIMEOUT"
    assert time.monotonic() - started < 6
    pid = int(pid_file.read_text().strip())
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        pytest.fail("descendant process survived timeout")


def test_script_cooperative_cancellation(settings_factory):
    settings = settings_factory()
    ctx = context(settings)
    trigger = threading.Timer(0.2, ctx.cancel_event.set)
    trigger.start()
    started = time.monotonic()
    try:
        with pytest.raises(MethodCancelled):
            run(PythonExecMethod(settings).execute(ctx, {
                "code": "import time\ntime.sleep(10)",
                "timeout_seconds": 30,
            }))
    finally:
        trigger.cancel()
    assert time.monotonic() - started < 6


def test_script_temporary_files_cleaned_on_success_and_failure(settings_factory):
    settings = settings_factory()
    ctx = context(settings)
    out = run(PythonEvalMethod(settings).execute(ctx, {"code": "result = 'ok'"}))
    assert out["result"] == "ok"
    base = os.path.join(settings.script_workdir, ctx.run_id)
    assert not [n for n in os.listdir(base) if n.startswith(".duracron_")]
    with pytest.raises(MethodExecutionError) as error:
        run(PythonEvalMethod(settings).execute(ctx, {"code": "result = {1, 2}"}))
    assert error.value.code == "SCRIPT_FAILED"
    assert not [n for n in os.listdir(base) if n.startswith(".duracron_")]


def test_template_policies_and_errors(settings_factory):
    settings = settings_factory()
    ctx = context(settings)
    method = TemplateRenderMethod(settings)
    assert run(method.execute(ctx, {
        "template": "Hello {{ name }}", "data": {"name": "x"},
    }))["text"] == "Hello x"
    assert run(method.execute(ctx, {
        "template": "{{ missing }}", "strict": False,
    }))["text"] == ""
    for inputs in (
        {"template": "{{ missing }}"},
        {"template": "{{ invalid"},
        {"template": '{% include "x" %}'},
        {"template": "{{ ''.__class__.__mro__ }}"},
    ):
        with pytest.raises(MethodBusinessError) as error:
            run(method.execute(ctx, inputs))
        assert error.value.code == "TEMPLATE_RENDER_FAILED", inputs
    with pytest.raises(MethodBusinessError) as error:
        run(method.execute(ctx, {"template": "x" * 65537}))
    assert error.value.code == "METHOD_INPUT_INVALID"


def test_template_output_budget(settings_factory):
    settings = settings_factory(max_inline_output_bytes=8)
    ctx = context(settings)
    method = TemplateRenderMethod(settings)
    assert run(method.execute(ctx, {"template": "12345678"}))["text"] == "12345678"
    assert run(method.execute(ctx, {"template": "éééé"}))["text"] == "éééé"
    with pytest.raises(MethodBusinessError) as error:
        run(method.execute(ctx, {"template": "123456789"}))
    assert error.value.code == "TEMPLATE_OUTPUT_TOO_LARGE"
    with pytest.raises(MethodBusinessError) as error:
        run(method.execute(ctx, {"template": "ééééa"}))
    assert error.value.code == "TEMPLATE_OUTPUT_TOO_LARGE"


def test_template_compile_counts_and_concurrent_render_isolation(settings_factory, monkeypatch):
    import jinja2

    from concurrent.futures import ThreadPoolExecutor

    core_methods._TEMPLATE_CACHE.clear()
    compiled = []
    original = jinja2.Environment.compile

    def spy(self, source, *args, **kwargs):
        compiled.append(source)
        return original(self, source, *args, **kwargs)

    monkeypatch.setattr(jinja2.Environment, "compile", spy)
    settings = settings_factory()
    ctx = context(settings)
    method = TemplateRenderMethod(settings)
    for i in range(5):
        out = run(method.execute(ctx, {"template": "Hello {{ n }}", "data": {"n": i}}))
        assert out["text"] == f"Hello {i}"
    assert compiled == ["Hello {{ n }}"]
    run(method.execute(ctx, {"template": "Hello {{ n }}", "strict": False, "data": {"n": 1}}))
    assert len(compiled) == 2
    for template in ("A{{ x }}", "B{{ x }}"):
        run(method.execute(ctx, {"template": template, "data": {"x": 1}}))
    assert len(compiled) == 4
    warmed = run(method.execute(ctx, {"template": "row {{ i }}", "data": {"i": -1}}))
    assert warmed["text"] == "row -1"

    def worker(i):
        return run(method.execute(ctx, {"template": "row {{ i }}", "data": {"i": i}}))["text"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(worker, range(64)))
    assert results == [f"row {i}" for i in range(64)]
    assert Counter(compiled)["row {{ i }}"] == 1


def test_template_cache_is_size_bounded():
    cache = core_methods._TemplateCache(max_entries=2, max_bytes=10)
    cache.put((True, "a"), object(), 4)
    cache.put((True, "b"), object(), 4)
    cache.put((True, "c"), object(), 4)
    assert cache.get((True, "a")) is None
    assert cache.get((True, "b")) is not None and cache.get((True, "c")) is not None
    cache.put((True, "x"), object(), 11)
    assert cache.get((True, "x")) is None
