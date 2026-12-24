"""Built-in Execution Backend package (SQLite queue, workers, leases, recovery)."""
from app.execution.builtin.backend import BuiltinExecutionBackend, run_row_to_dict
from app.execution.builtin.recovery import RecoveryService
from app.execution.builtin.worker import WorkerPool

__all__ = ["BuiltinExecutionBackend", "RecoveryService", "WorkerPool", "run_row_to_dict"]
