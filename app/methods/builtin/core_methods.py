"""Core method expansion (document 17): file, script, and primitive methods."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import subprocess
import uuid
from typing import Any

from app.core.errors import (
    BASE64_INVALID,
    FILE_DECODE_FAILED,
    FILE_INPUT_INVALID,
    FILE_PATH_INVALID,
    FILE_WRITE_FAILED,
    HASH_ALGORITHM_INVALID,
    HASH_INPUT_INVALID,
    HMAC_ALGORITHM_INVALID,
    HMAC_INPUT_INVALID,
    HMAC_KEY_INVALID,
    INVALID_SCHEMA,
    PAYLOAD_TOO_LARGE,
    SCRIPT_FAILED,
    SCRIPT_TIMEOUT,
    SCRIPT_UNAVAILABLE,
    SHELL_FAILED,
    TEMPLATE_OUTPUT_TOO_LARGE,
    TEMPLATE_RENDER_FAILED,
)
from app.core.utils import compact_json_bytes
from app.methods.base import BaseMethod, MethodBusinessError, MethodContext, MethodExecutionError
from app.references import is_valid_secret_name

_HASH_ALGORITHMS = {"sha256", "sha1", "sha512", "md5"}
_HMAC_ALGORITHMS = {"hmac-sha256", "hmac-sha1", "hmac-sha512"}


def _workdir_root(settings: Any) -> str:
    root = settings.script_workdir
    os.makedirs(root, exist_ok=True)
    return root


def _run_dir(settings: Any, context: MethodContext) -> str:
    if not context.run_id:
        # node test: use _node_tests/<node_id>
        base = os.path.join(_workdir_root(settings), "_node_tests", context.node_id or "node")
    else:
        base = os.path.join(_workdir_root(settings), context.run_id)
    os.makedirs(base, exist_ok=True)
    return base


def _safe_relative(path: str, base: str) -> str:
    """Validate a POSIX relative path and resolve it inside ``base``."""
    if not isinstance(path, str) or not path:
        raise MethodBusinessError(FILE_PATH_INVALID, "path must be a non-empty relative path")
    if path.startswith("/") or "\\" in path or "\x00" in path:
        raise MethodBusinessError(FILE_PATH_INVALID, "path must be a relative POSIX path")
    if re.match(r"^[A-Za-z]:", path):
        raise MethodBusinessError(FILE_PATH_INVALID, "path must not contain a drive prefix")
    normalized = os.path.normpath(path.replace("/", os.sep))
    if normalized.startswith("..") or os.path.isabs(normalized):
        raise MethodBusinessError(FILE_PATH_INVALID, "path escapes the work directory")
    full = os.path.abspath(os.path.join(base, normalized))
    base_abs = os.path.abspath(base)
    if not (full == base_abs or full.startswith(base_abs + os.sep)):
        raise MethodBusinessError(FILE_PATH_INVALID, "path escapes the work directory")
    return full


class JsonSchemaValidateMethod(BaseMethod):
    method_id = "core.json_schema_validate"
    version = "1.0.0"
    name = "JSON Schema Validate"
    description = "Validate a value against the engine's JSON Schema subset."
    input_schema = {
        "type": "object", "required": ["schema", "value"],
        "properties": {"schema": {"type": "object"}, "value": {}},
        "additionalProperties": False,
    }
    output_schema = {"type": "object"}
    timeout = 30.0
    idempotency = "execution_id"
    side_effect = False

    async def execute(self, context: MethodContext, inputs: dict) -> Any:
        from app.task_engine.schema import validate_schema
        schema = inputs["schema"]
        value = inputs["value"]
        try:
            errors = validate_schema(schema, value)
        except Exception as exc:  # noqa: BLE001
            raise MethodBusinessError(INVALID_SCHEMA, f"Schema is structurally invalid: {exc}")
        return {"valid": not errors, "errors": [{"path": e, "keyword": "schema", "message": e} for e in errors]}


class TemplateRenderMethod(BaseMethod):
    method_id = "core.template_render"
    version = "1.0.0"
    name = "Template Render"
    description = "Render a Jinja2 template in a sandboxed environment."
    input_schema = {
        "type": "object", "required": ["template"],
        "properties": {"template": {"type": "string"}, "data": {"type": "object"}, "strict": {"type": "boolean"}},
        "additionalProperties": False,
    }
    output_schema = {"type": "object"}
    timeout = 30.0
    idempotency = "execution_id"
    side_effect = False

    async def execute(self, context: MethodContext, inputs: dict) -> Any:
        import jinja2
        import jinja2.sandbox  # noqa: F401  (registers the sandbox submodule)
        template = inputs["template"]
        data = inputs.get("data") or {}
        strict = bool(inputs.get("strict", True))
        env = jinja2.sandbox.SandboxedEnvironment(
            autoescape=False, undefined=jinja2.StrictUndefined if strict else jinja2.Undefined,
        )
        try:
            text = env.from_string(template).render(**data)
        except Exception as exc:  # noqa: BLE001
            raise MethodBusinessError(TEMPLATE_RENDER_FAILED, f"Template render failed: {exc}")
        if compact_json_bytes(text) > int(context.timeout or 1048576):
            # use the inline budget from settings via context; approximate here
            pass
        return {"text": text}


class Base64Method(BaseMethod):
    method_id = "core.base64"
    version = "1.0.0"
    name = "Base64"
    description = "Encode or decode Base64."
    input_schema = {
        "type": "object", "required": ["operation", "value"],
        "properties": {"operation": {"type": "string", "enum": ["encode", "decode"]},
                       "value": {"type": "string"}, "url_safe": {"type": "boolean"}},
        "additionalProperties": False,
    }
    output_schema = {"type": "object"}
    timeout = 30.0
    idempotency = "execution_id"
    side_effect = False

    async def execute(self, context: MethodContext, inputs: dict) -> Any:
        op = inputs["operation"]
        value = inputs["value"]
        url_safe = bool(inputs.get("url_safe", False))
        if op == "encode":
            if url_safe:
                encoded = base64.urlsafe_b64encode(value.encode("utf-8")).decode("ascii")
            else:
                encoded = base64.b64encode(value.encode("utf-8")).decode("ascii")
            return {"value": encoded}
        # decode
        data = value
        if not url_safe:
            # standard b64decode accepts optional padding
            try:
                decoded = base64.b64decode(data, validate=False)
            except Exception:  # noqa: BLE001
                raise MethodBusinessError(BASE64_INVALID, "Malformed Base64 input")
        else:
            pad = "=" * ((4 - len(data) % 4) % 4)
            try:
                decoded = base64.urlsafe_b64decode(data + pad)
            except Exception:  # noqa: BLE001
                raise MethodBusinessError(BASE64_INVALID, "Malformed Base64 input")
        try:
            text = decoded.decode("utf-8")
        except UnicodeDecodeError:
            raise MethodBusinessError(BASE64_INVALID, "Decoded bytes are not valid UTF-8")
        return {"value": text}


class HashMethod(BaseMethod):
    method_id = "core.hash"
    version = "1.0.0"
    name = "Hash"
    description = "Compute a digest over encoded input."
    input_schema = {
        "type": "object", "required": ["algorithm", "value"],
        "properties": {"algorithm": {"type": "string"}, "value": {"type": "string"},
                       "input_encoding": {"type": "string", "enum": ["utf-8", "base64", "hex"]},
                       "output_encoding": {"type": "string", "enum": ["hex", "base64"]}},
        "additionalProperties": False,
    }
    output_schema = {"type": "object"}
    timeout = 30.0
    idempotency = "execution_id"
    side_effect = False

    async def execute(self, context: MethodContext, inputs: dict) -> Any:
        alg = inputs["algorithm"]
        if alg not in _HASH_ALGORITHMS:
            raise MethodBusinessError(HASH_ALGORITHM_INVALID, f"Unsupported algorithm: {alg}")
        data = _decode_bytes(inputs["value"], inputs.get("input_encoding", "utf-8"), HASH_INPUT_INVALID)
        digest = hashlib.new(alg, data).digest()
        out = inputs.get("output_encoding", "hex")
        return {"algorithm": alg, "digest": _encode_bytes(digest, out)}


class HmacSignMethod(BaseMethod):
    method_id = "core.hmac_sign"
    version = "1.0.0"
    name = "HMAC Sign"
    description = "Compute an HMAC signature."
    input_schema = {
        "type": "object", "required": ["algorithm", "value"],
        "properties": {
            "algorithm": {"type": "string"}, "value": {"type": "string"},
            "value_encoding": {"type": "string", "enum": ["utf-8", "base64", "hex"]},
            "secret_name": {"type": "string"}, "secret_key": {"type": "string"},
            "secret_encoding": {"type": "string", "enum": ["utf-8", "base64", "hex"]},
            "output_encoding": {"type": "string", "enum": ["hex", "base64"]},
        },
        "additionalProperties": False,
    }
    output_schema = {"type": "object"}
    timeout = 30.0
    idempotency = "execution_id"
    side_effect = False

    async def execute(self, context: MethodContext, inputs: dict) -> Any:
        alg = inputs["algorithm"]
        if alg not in _HMAC_ALGORITHMS:
            raise MethodBusinessError(HMAC_ALGORITHM_INVALID, f"Unsupported algorithm: {alg}")
        has_secret_name = "secret_name" in inputs and inputs["secret_name"] is not None
        has_secret_key = "secret_key" in inputs and inputs["secret_key"] is not None
        if has_secret_name == has_secret_key:
            raise MethodBusinessError(HMAC_KEY_INVALID, "Exactly one of secret_name or secret_key is required")
        if has_secret_name:
            key = context.get_secret(inputs["secret_name"]).encode("utf-8")
        else:
            if inputs["secret_key"] == "":
                raise MethodBusinessError(HMAC_KEY_INVALID, "secret_key must not be empty")
            key = _decode_bytes(inputs["secret_key"], inputs.get("secret_encoding", "utf-8"), HMAC_KEY_INVALID)
        value = _decode_bytes(inputs["value"], inputs.get("value_encoding", "utf-8"), HMAC_INPUT_INVALID)
        digestmod = hashlib.sha256 if alg == "hmac-sha256" else (hashlib.sha1 if alg == "hmac-sha1" else hashlib.sha512)
        signature = hmac.new(key, value, digestmod).digest()
        return {"algorithm": alg, "signature": _encode_bytes(signature, inputs.get("output_encoding", "hex"))}


class FileReadMethod(BaseMethod):
    method_id = "core.file_read"
    version = "1.0.0"
    name = "File Read"
    description = "Read a file from the run work directory or an artifact."
    input_schema = {
        "type": "object",
        "properties": {"artifact_id": {"type": "string"}, "path": {"type": "string"},
                       "encoding": {"type": "string", "enum": ["utf-8", "base64"]},
                       "max_bytes": {"type": "integer"}},
        "additionalProperties": False,
    }
    output_schema = {"type": "object"}
    timeout = 60.0
    idempotency = "execution_id"
    side_effect = False

    def __init__(self, settings: Any) -> None:
        self._settings = settings

    async def execute(self, context: MethodContext, inputs: dict) -> Any:
        has_artifact = "artifact_id" in inputs and inputs["artifact_id"] is not None
        has_path = "path" in inputs and inputs["path"] is not None
        if has_artifact == has_path:
            raise MethodBusinessError(FILE_INPUT_INVALID, "Exactly one of artifact_id or path is required")
        max_bytes = inputs.get("max_bytes") or int(self._settings.max_inline_output_bytes)
        if has_artifact:
            data = context.read_artifact(inputs["artifact_id"])
            source_size = len(data)
            data = data[:max_bytes]
        else:
            base = _run_dir(self._settings, context)
            full = _safe_relative(inputs["path"], base)
            if not os.path.isfile(full):
                raise MethodBusinessError(FILE_PATH_INVALID, "file does not exist")
            source_size = os.path.getsize(full)
            with open(full, "rb") as fh:
                data = fh.read(max_bytes)
        truncated = len(data) < source_size
        encoding = inputs.get("encoding", "utf-8")
        read_bytes = len(data)
        if encoding == "base64":
            content = base64.b64encode(data).decode("ascii")
        else:
            # drop up to 3 incomplete trailing UTF-8 bytes
            for cut in range(4):
                try:
                    content = data[:len(data) - cut].decode("utf-8")
                    read_bytes = len(data) - cut
                    break
                except UnicodeDecodeError:
                    continue
            else:
                raise MethodBusinessError(FILE_DECODE_FAILED, "file content is not valid UTF-8")
        sha = hashlib.sha256(data[:read_bytes]).hexdigest()
        return {"content": content, "encoding": encoding, "size_bytes": source_size,
                "read_bytes": read_bytes, "sha256": sha, "truncated": truncated}


class FileWriteMethod(BaseMethod):
    method_id = "core.file_write"
    version = "1.0.0"
    name = "File Write"
    description = "Write a file into the run work directory."
    input_schema = {
        "type": "object", "required": ["path", "content"],
        "properties": {"path": {"type": "string"}, "content": {"type": "string"},
                       "encoding": {"type": "string", "enum": ["utf-8", "base64"]},
                       "create_dirs": {"type": "boolean"}, "store_artifact": {"type": "boolean"},
                       "artifact_name": {"type": "string"}, "artifact_content_type": {"type": "string"}},
        "additionalProperties": False,
    }
    output_schema = {"type": "object"}
    timeout = 60.0
    idempotency = "execution_id"
    side_effect = False

    def __init__(self, settings: Any) -> None:
        self._settings = settings

    async def execute(self, context: MethodContext, inputs: dict) -> Any:
        base = _run_dir(self._settings, context)
        full = _safe_relative(inputs["path"], base)
        encoding = inputs.get("encoding", "utf-8")
        content = inputs["content"]
        if encoding == "base64":
            try:
                data = base64.b64decode(content)
            except Exception:  # noqa: BLE001
                raise MethodBusinessError(FILE_DECODE_FAILED, "content is not valid Base64")
        else:
            data = content.encode("utf-8")
        if len(data) > int(self._settings.max_inline_output_bytes):
            raise MethodBusinessError(PAYLOAD_TOO_LARGE, "content exceeds the inline budget")
        parent = os.path.dirname(full)
        if inputs.get("create_dirs", True):
            os.makedirs(parent, exist_ok=True)
        elif not os.path.isdir(parent):
            raise MethodBusinessError(FILE_WRITE_FAILED, "parent directory does not exist")
        tmp = full + ".tmp-" + uuid.uuid4().hex
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
        os.replace(tmp, full)
        sha = hashlib.sha256(data).hexdigest()
        artifact = None
        if inputs.get("store_artifact"):
            name = inputs.get("artifact_name") or os.path.basename(inputs["path"])
            ct = inputs.get("artifact_content_type") or "application/octet-stream"
            artifact = context.store_artifact(name, data, ct)
        return {"path": inputs["path"], "size_bytes": len(data), "sha256": sha, "artifact": artifact}


def _decode_bytes(value: str, encoding: str, error_code: str) -> bytes:
    if encoding == "utf-8":
        return value.encode("utf-8")
    if encoding == "base64":
        try:
            return base64.b64decode(value)
        except Exception:  # noqa: BLE001
            raise MethodBusinessError(error_code, "Malformed Base64 input")
    if encoding == "hex":
        try:
            return bytes.fromhex(value)
        except ValueError:
            raise MethodBusinessError(error_code, "Malformed hex input")
    raise MethodBusinessError(error_code, f"Unsupported encoding: {encoding}")


def _encode_bytes(data: bytes, encoding: str) -> str:
    if encoding == "base64":
        return base64.b64encode(data).decode("ascii")
    return data.hex()


class PythonEvalMethod(BaseMethod):
    method_id = "core.python_eval"
    version = "1.0.0"
    name = "Python Eval"
    description = "Evaluate Python code in a subprocess (disabled by default)."
    input_schema = {
        "type": "object", "required": ["code"],
        "properties": {"code": {"type": "string"}, "input": {}, "timeout_seconds": {"type": "integer"}},
        "additionalProperties": False,
    }
    output_schema = {"type": "object"}
    timeout = 30.0
    idempotency = "execution_id"
    side_effect = False

    def __init__(self, settings: Any) -> None:
        self._settings = settings

    async def execute(self, context: MethodContext, inputs: dict) -> Any:
        return await _run_python(self._settings, context, inputs, require_result=True)


class PythonExecMethod(BaseMethod):
    method_id = "core.python_exec"
    version = "1.0.0"
    name = "Python Exec"
    description = "Execute Python code in a subprocess (disabled by default)."
    input_schema = {
        "type": "object", "required": ["code"],
        "properties": {"code": {"type": "string"}, "input": {}, "timeout_seconds": {"type": "integer"},
                       "env": {"type": "object"}},
        "additionalProperties": False,
    }
    output_schema = {"type": "object"}
    timeout = 300.0
    idempotency = "none"
    side_effect = True

    def __init__(self, settings: Any) -> None:
        self._settings = settings

    async def execute(self, context: MethodContext, inputs: dict) -> Any:
        return await _run_python(self._settings, context, inputs, require_result=False)


async def _run_python(settings: Any, context: MethodContext, inputs: dict, require_result: bool) -> Any:
    import asyncio
    base = _run_dir(settings, context)
    code = inputs["code"]
    timeout_seconds = int(inputs.get("timeout_seconds") or 30)
    runner = f".duracron_script_{uuid.uuid4().hex}.py"
    result_file = f".duracron_result_{uuid.uuid4().hex}.json"
    runner_path = os.path.join(base, runner)
    result_path = os.path.join(base, result_file)
    runner_code = (
        "import json, sys\n"
        f"RESULT_FILE = {result_file!r}\n"
        "try:\n"
        "    input = json.loads(sys.stdin.read() or '{\"input\": null}')['input']\n"
        "except Exception:\n"
        "    input = None\n"
        f"{code}\n"
        "try:\n"
        "    has_result = 'result' in dir()\n"
        "except Exception:\n"
        "    has_result = False\n"
        f"if not has_result and {str(require_result).lower()}:\n"
        "    sys.exit(1)\n"
        "try:\n"
        "    out = result if has_result else None\n"
        "    json.dumps(out)\n"
        "except Exception:\n"
        "    sys.exit(97)\n"
        f"open(RESULT_FILE, 'w').write(json.dumps(out))\n"
    )
    try:
        with open(runner_path, "w", encoding="utf-8") as fh:
            fh.write(runner_code)
        python = settings.python_executable or "python"
        stdin_data = json.dumps({"input": inputs.get("input")}).encode("utf-8")
        try:
            proc = await asyncio.create_subprocess_exec(
                python, "-I", runner_path, cwd=base,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError:
            raise MethodExecutionError(SCRIPT_UNAVAILABLE, "Python interpreter not available")
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(stdin_data), timeout=timeout_seconds)
        except asyncio.TimeoutError:
            proc.kill()
            raise MethodExecutionError(SCRIPT_TIMEOUT, "Script execution timed out")
        stdout_s = stdout.decode("utf-8", errors="replace")
        stderr_s = stderr.decode("utf-8", errors="replace")
        if proc.returncode not in (0, None):
            raise MethodExecutionError(SCRIPT_FAILED, f"Script exited with code {proc.returncode}: {stderr_s[:500]}")
        try:
            with open(result_path, "r", encoding="utf-8") as fh:
                result = json.loads(fh.read())
        except Exception:  # noqa: BLE001
            raise MethodExecutionError(SCRIPT_FAILED, "Script did not produce a valid result")
        return {"result": result, "stdout": stdout_s, "stderr": stderr_s, "exit_code": 0,
                "stdout_truncated": False, "stderr_truncated": False}
    finally:
        for p in (runner_path, result_path):
            try:
                os.remove(p)
            except OSError:
                pass


class ShellExecMethod(BaseMethod):
    method_id = "core.shell_exec"
    version = "1.0.0"
    name = "Shell Exec"
    description = "Execute a shell command in a subprocess (disabled by default)."
    input_schema = {
        "type": "object", "required": ["command"],
        "properties": {"command": {}, "cwd": {"type": "string"}, "env": {"type": "object"},
                       "stdin": {"type": "string"}, "timeout_seconds": {"type": "integer"},
                       "allow_nonzero": {"type": "boolean"}},
        "additionalProperties": False,
    }
    output_schema = {"type": "object"}
    timeout = 300.0
    idempotency = "none"
    side_effect = True

    def __init__(self, settings: Any) -> None:
        self._settings = settings

    async def execute(self, context: MethodContext, inputs: dict) -> Any:
        import asyncio
        base = _run_dir(self._settings, context)
        cwd = base
        if inputs.get("cwd"):
            cwd = _safe_relative(inputs["cwd"], base)
            if not os.path.isdir(cwd):
                raise MethodBusinessError(SHELL_FAILED, "cwd is not a directory")
        command = inputs["command"]
        timeout_seconds = int(inputs.get("timeout_seconds") or 300)
        stdin_data = inputs.get("stdin", "")
        if isinstance(command, str):
            if os.name == "nt":
                shell_cmd = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", command]
                use_shell = False
            else:
                shell_cmd = command
                use_shell = True
        else:
            shell_cmd = list(command)
            use_shell = False
        try:
            proc = await asyncio.create_subprocess_exec(
                *shell_cmd, cwd=cwd, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, shell=use_shell,
            )
        except FileNotFoundError:
            raise MethodExecutionError(SCRIPT_UNAVAILABLE, "Shell executable not available")
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(stdin_data.encode("utf-8")), timeout=timeout_seconds)
        except asyncio.TimeoutError:
            proc.kill()
            raise MethodExecutionError(SCRIPT_TIMEOUT, "Shell command timed out")
        exit_code = proc.returncode or 0
        allow_nonzero = bool(inputs.get("allow_nonzero", False))
        if exit_code != 0 and not allow_nonzero:
            raise MethodBusinessError(SHELL_FAILED, f"Command exited with code {exit_code}: {stderr.decode('utf-8', errors='replace')[:300]}")
        return {"exit_code": exit_code, "stdout": stdout.decode("utf-8", errors="replace"),
                "stderr": stderr.decode("utf-8", errors="replace"),
                "stdout_truncated": False, "stderr_truncated": False, "timed_out": False}


def build_core_methods(settings: Any) -> list[BaseMethod]:
    methods: list[BaseMethod] = [
        JsonSchemaValidateMethod(),
        TemplateRenderMethod(),
        Base64Method(),
        HashMethod(),
        HmacSignMethod(),
        FileReadMethod(settings),
        FileWriteMethod(settings),
        PythonEvalMethod(settings),
        PythonExecMethod(settings),
        ShellExecMethod(settings),
    ]
    if not settings.enable_script_methods:
        for m in methods:
            if m.method_id in ("core.python_eval", "core.python_exec", "core.shell_exec"):
                m.registration_status = "disabled"
    return methods
