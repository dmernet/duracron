"""Private work scopes. Only dispatch can issue a lease on a scope."""

import asyncio
import logging
import os
import re
import shutil
import stat
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from pathlib import Path

log = logging.getLogger(__name__)
RUN = re.compile(r"(?:test)?run_[a-f0-9]{32}")
REQUEST = re.compile(r"[a-f0-9]{32}")
FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


@contextmanager
def opened(path, create=False):
    fd = os.open("/", FLAGS)
    try:
        for name in path.parts[1:]:
            if create:
                try:
                    os.mkdir(name, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(name, FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        if not os.path.samestat(os.fstat(fd), path.lstat()):
            raise ValueError(f"Directory changed: {path}")
        yield fd
    finally:
        os.close(fd)


def prepare(settings):
    raw = Path(settings.script_workdir).absolute()
    try:
        root = raw.parent.resolve() / raw.name
        if root == Path("/") or raw.is_symlink() or raw.name in ("", ".."):
            raise ValueError(f"Unsafe work root {raw}")
        for item in (
            settings.plugin_dir,
            settings.artifacts_dir,
            settings.engine_db_path,
            settings.business_db_path,
        ):
            path = Path(item).absolute()
            for candidate, target in (
                (Path(os.path.abspath(raw)), Path(os.path.abspath(path))),
                (root, path.parent.resolve() / path.name),
                (root, path.resolve()),
            ):
                if target.is_relative_to(candidate) or (
                    item in (settings.plugin_dir, settings.artifacts_dir)
                    and candidate.is_relative_to(target)
                ):
                    raise ValueError(f"Work root {root} overlaps {item}")
        with opened(root, True) as fd:
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise ValueError(
                    f"{root} must belong to the effective user with mode 0700"
                )
            previous = getattr(settings, "_work_identity", info)
            if not os.path.samestat(info, previous):
                raise ValueError(f"Work root changed: {root}")
            name = ".probe-" + os.urandom(16).hex()
            probe = os.open(
                name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd
            )
            try:
                try:
                    if os.write(probe, b"x") != 1:
                        raise OSError("Short probe write")
                finally:
                    os.close(probe)
            finally:
                os.unlink(name, dir_fd=fd)
            settings._work_identity = info
            settings.script_workdir = str(root)
    except Exception:
        log.exception("Cannot prepare work root %s", raw)
        raise


@contextmanager
def descend(fd, path, identities, create=False):
    if create and path not in identities:
        try:
            os.mkdir(path.name, 0o700, dir_fd=fd)
        except FileExistsError:
            pass
    child = os.open(path.name, FLAGS, dir_fd=fd)
    try:
        info = os.fstat(child)
        if not os.path.samestat(
            identities.setdefault(path, info), info
        ) or not os.path.samestat(info, path.lstat()):
            raise ValueError(f"Directory changed: {path}")
        yield child
    finally:
        os.close(child)


class Scope:
    def __init__(self, manager, key):
        self.manager, self.key = manager, key
        self.cleaning = False
        self.refs = 0
        self.retired = False
        self.identities = {}

    def acquire(self):
        with self.manager.lock:
            if self.retired:
                raise ValueError("Retired work scope")
            self.refs += 1
            return self

    def release(self):
        with self.manager.lock:
            self.refs -= 1
            clean = self.retired and not self.refs
        if clean:
            self.manager.clean(self)

    async def run_test_file(self, operation, context, inputs):
        # asyncio.run drains its default executor before returning. Keep late
        # file work bounded and leased independently of the request loop.
        from app.core.errors import CONCURRENCY_LIMIT_EXCEEDED, EngineError

        slots = self.manager.file_slots
        self.acquire()
        if not slots.acquire(blocking=False):
            self.release()
            raise EngineError(CONCURRENCY_LIMIT_EXCEEDED, "Node test file workers busy",
                              details={"limit_kind": "test", "limit": self.manager.file_limit})

        def finished(_):
            try:
                self.release()
            finally:
                slots.release()

        try:
            future = self.manager.file_pool.submit(operation, context, inputs)
        except BaseException:
            finished(None)
            raise
        future.add_done_callback(finished)
        return await asyncio.wrap_future(future)

    def directory(self, ctx):
        from app.task_engine.validator import NODE_ID_RE

        key = (ctx.run_id,) if ctx.run_id else ("_node_tests", ctx.node_test_request_id)
        if key != self.key or not NODE_ID_RE.fullmatch(ctx.node_id):
            raise ValueError("Invalid work scope")
        parts = key if ctx.run_id else (*key, ctx.node_id)
        with self.manager.lock:
            if self.retired or not self.refs:
                raise ValueError("Closed work scope")
            path = self.manager.root
            with self.manager.open_root() as fd, ExitStack() as stack:
                for part in parts:
                    path /= part
                    fd = stack.enter_context(descend(fd, path, self.identities, True))
            return str(path)


class Workdirs:
    def __init__(self, settings, db):
        self.root = Path(settings.script_workdir)
        self.identity = settings._work_identity
        self.db = db
        self.lock = threading.RLock()
        self.scopes = {}
        self.pending = set()
        self.file_limit = settings.max_concurrent_test_runs
        self.file_slots = threading.BoundedSemaphore(self.file_limit)
        self.file_pool = ThreadPoolExecutor(self.file_limit, thread_name_prefix="node-test-file")

    def close(self):
        self.file_pool.shutdown(wait=True)

    @contextmanager
    def open_root(self):
        with opened(self.root) as fd:
            if not os.path.samestat(os.fstat(fd), self.identity):
                raise ValueError("Work root changed")
            yield fd

    def issue(self, key):
        if not (
            (len(key) == 1 and RUN.fullmatch(key[0]))
            or (len(key) == 2 and key[0] == "_node_tests" and REQUEST.fullmatch(key[1]))
        ):
            raise ValueError("Invalid work scope")
        with self.lock:
            return self.scopes.setdefault(key, Scope(self, key)).acquire()

    def dispatch(self, job, worker):
        scope = self.issue((job.run_id,))
        try:
            with self.db.read() as conn:
                if not conn.exec_driver_sql(
                    "SELECT 1 FROM execution_jobs j JOIN runs r USING(run_id) WHERE job_id=? AND run_id=? "
                    "AND locked_by=? AND lease_version=? AND locked_until>? AND j.status='running' AND r.status='running'",
                    (job.job_id, job.run_id, worker, job.lease_version, time.time()),
                ).first():
                    raise ValueError("Expired work claim")
            return scope
        except BaseException:
            scope.release()
            self.check(scope)
            raise

    def check(self, scope):
        try:
            with self.db.read() as conn:
                row = conn.exec_driver_sql(
                    "SELECT status FROM runs WHERE run_id=?", scope.key
                ).first()
            if row and row[0] not in ("success", "failed", "cancelled"):
                return
        except Exception:
            self.retry(scope)
            return
        self.retire(scope.key)

    def retire(self, key):
        with self.lock:
            scope = self.scopes.setdefault(key, Scope(self, key))
            scope.retired = True
            if scope.refs:
                return
        self.clean(scope)

    def retry(self, scope):
        log.exception("Work cleanup deferred for %s", scope.key)
        with self.lock:
            scope.cleaning = False
            self.pending.add(scope)

    def clean(self, scope):
        with self.lock:
            if scope.cleaning or self.scopes.get(scope.key) is not scope or scope.refs:
                return
            scope.cleaning = True
            self.pending.discard(scope)
        path = self.root.joinpath(*scope.key)
        try:
            if len(scope.key) == 1:
                # Most Runs never request a directory. A missing entry needs
                # neither a second database snapshot nor a directory walk.
                if not scope.identities:
                    path.lstat()
                with self.db.read() as conn:
                    row = conn.exec_driver_sql(
                        "SELECT status FROM runs WHERE run_id=?", scope.key
                    ).first()
                if row and row[0] not in ("success", "failed", "cancelled"):
                    with self.lock:
                        scope.retired = False
                        scope.cleaning = False
                    return
            with self.open_root() as fd, ExitStack() as stack:
                if len(scope.key) == 2:
                    fd = stack.enter_context(descend(fd, path.parent, scope.identities))
                info = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISDIR(info.st_mode) or not os.path.samestat(
                    scope.identities.get(path, info), info
                ):
                    raise ValueError(f"Unsafe cleanup target {path}")
                shutil.rmtree(path.name, dir_fd=fd)
        except FileNotFoundError:
            pass
        except Exception:
            self.retry(scope)
            return
        with self.lock:
            self.scopes.pop(scope.key, None)

    def maintain(self):
        with self.lock:
            pending, self.pending = self.pending, set()
        for scope in pending:
            if scope.retired:
                self.clean(scope)
            else:
                self.check(scope)

    def sweep(self):
        from app.task_engine.validator import NODE_ID_RE

        cutoff = time.time_ns() - 86400 * 10**9
        for prefix in ((), ("_node_tests",)):
            try:
                with self.open_root() as fd, ExitStack() as stack:
                    parents = {}
                    if prefix:
                        fd = stack.enter_context(
                            descend(fd, self.root.joinpath(*prefix), parents)
                        )
                    for name in os.listdir(fd):
                        if not prefix and name == "_node_tests":
                            continue
                        key = (*prefix, name)
                        try:
                            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                            valid = (
                                (REQUEST.fullmatch(name) or NODE_ID_RE.fullmatch(name))
                                if prefix
                                else RUN.fullmatch(name)
                            )
                            if not valid or not stat.S_ISDIR(info.st_mode):
                                log.warning("Skipping unsafe work entry %s", key)
                                continue
                            if prefix and info.st_mtime_ns >= cutoff:
                                continue
                            scope = self.scopes.setdefault(key, Scope(self, key))
                            scope.identities.update(parents)
                            scope.identities[self.root.joinpath(*key)] = info
                            if prefix:
                                self.retire(key)
                            else:
                                self.check(scope)
                        except Exception:
                            log.exception("Work sweep failed for %s", key)
            except FileNotFoundError:
                continue
            except Exception:
                log.exception("Cannot sweep %s", prefix)


def after_commit(conn, rid):
    if RUN.fullmatch(rid) and "retire_work" in conn.info:
        conn.info["retire_work"].add(rid)
