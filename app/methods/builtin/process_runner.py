"""Subprocess lifecycle shared by the opt-in script methods."""
import asyncio
import os
import re
import signal
from contextlib import suppress

from app.methods.base import MethodBusinessError, MethodExecutionError


def environment(settings, overlay):
    names = {key.strip() for key in settings.script_env_allowlist.split(",")}
    if os.name == "nt":
        names.update(("SystemRoot", "COMSPEC"))
    if not isinstance(overlay, dict) or len(overlay) > 100 or any(
        not isinstance(k, str) or not re.fullmatch("[A-Za-z_][A-Za-z_0-9]*", k)
        or not isinstance(v, str) or len(v) > 4096 or "\0" in v
        for k, v in overlay.items()
    ):
        raise MethodBusinessError("METHOD_INPUT_INVALID", "Invalid script environment")
    return {k: os.environ[k] for k in names if k in os.environ} | overlay


async def _drain(pipe, cap):
    kept = bytearray()
    overflow = False
    while chunk := await pipe.read(65536):
        remaining = cap - len(kept)
        overflow |= len(chunk) > remaining
        kept.extend(chunk[:remaining])
    return kept.decode("utf-8", errors="replace"), overflow


async def _feed(pipe, data):
    with suppress(BrokenPipeError, ConnectionResetError):
        try:
            pipe.write(data)
            await pipe.drain()
        finally:
            pipe.close()
        await pipe.wait_closed()


async def _stop(proc, work):
    def terminate(force):
        with suppress(ProcessLookupError):
            if os.name == "posix":
                os.killpg(proc.pid, signal.SIGKILL if force else signal.SIGTERM)
            elif proc.returncode is None:
                proc.kill() if force else proc.terminate()

    terminate(False)
    await asyncio.wait([work], timeout=2)
    terminate(True)
    await proc.wait()
    await asyncio.gather(work, return_exceptions=True)


async def run_process(settings, context, argv, cwd, data, timeout, overlay):
    if type(timeout) is not int or not 1 <= timeout <= settings.script_timeout_seconds:
        raise MethodBusinessError("METHOD_INPUT_INVALID", "Invalid script timeout")
    env = environment(settings, overlay)
    context.raise_if_cancelled()
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, cwd=cwd, env=env, start_new_session=os.name == "posix",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except (OSError, ValueError) as exc:
        raise MethodExecutionError("SCRIPT_UNAVAILABLE", "Cannot start script interpreter") from exc
    cap = settings.script_output_max_bytes
    work = asyncio.gather(_feed(proc.stdin, data), _drain(proc.stdout, cap),
                          _drain(proc.stderr, cap), proc.wait())
    try:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + min(timeout, context.timeout or timeout)
        while not work.done():
            context.raise_if_cancelled()
            left = deadline - loop.time()
            if left <= 0:
                raise MethodExecutionError("SCRIPT_TIMEOUT", "Script execution timed out")
            await asyncio.wait([work], timeout=min(left, 0.05))
        _, (stdout, out_cut), (stderr, err_cut), code = work.result()
    except BaseException:
        await asyncio.shield(_stop(proc, work))
        raise
    if context.node_log_sink:
        from app.execution.resolve import redact_value
        for level, captured in (("info", stdout), ("error", stderr)):
            for line in redact_value(captured, context.redaction).splitlines():
                for start in range(0, max(1, len(line)), 4096):
                    context.node_log_sink(level, line[start:start + 4096], context.redaction)
    return dict(stdout=stdout, stderr=stderr, exit_code=code,
                stdout_truncated=out_cut, stderr_truncated=err_cut)
