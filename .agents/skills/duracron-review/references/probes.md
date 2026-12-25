# Evidence recipes

Run commands from the nested engine repository. Inspect current fixtures and environment first. Select probes that answer the user's question. The examples are optional. No production database, real recipients, customer data, secrets or installed plugin directories are needed.

## Baseline

- Record commit, branch, relevant changed and new paths, Python/SQLite versions, applicable migration heads and active feature flags without dumping secrets. Use git status --short, git diff --stat, git diff --cached --stat and git diff --check. Diff checks omit untracked changes. For a change review compare against the requested base.
- Use the project's virtual environment. If available, run Ruff on scoped files with --no-cache and --select E9,F821,F823,PLE1205,F841,F401. Review warnings manually. Preserve registration imports and calls with side effects.
- Inspect tests/conftest.py before running pytest. Its environment defaults may preserve inherited paths. Use a fresh disposable root and ensure both storage URLs, plugin, artifact and work directories resolve to test locations. Clear inherited ENGINE_ overrides in the test subprocess where feasible. Select relevant tests first, then run the full applicable suite when warranted. For example, exclude tests/test_test_runner.py and tests/test_official_packs.py under the default scope. Inspect collection for new excluded cases. Separate permission failures, skips, warnings and reruns from product failures.

## Repeatable counters

Run scripts/probe.py using the engine virtual environment. It constructs the metadata adapter directly on a temporary file, creates tables and traces SQL keywords for empty statistics, metrics and 100 messages. It uses neither the HTTP app nor external services. It also calls the current unbound scheduler helper with a fixed clock. If signatures or constraints change, adapt the fixture before interpreting a failure. The scheduler result checks one helper call only. Verify actual firing count separately with tick, controlled time and overlap allowed. Counts are observations, not permanent pass thresholds. Check output equivalence before claiming performance gains.

## Races and failure points

- Capture the expected serial outcomes for both operation orders. Use threading.Event or Barrier with bounded waits to pause after the last advisory read and before the authoritative write. Force the competing commit. Release barriers in finally, join with deadlines and collect thread exceptions. Compare rows, versions, events, claims, audit and files using fresh connections. Include a sequential control. A forced interleaving proves possibility, not frequency.
- For leases, test now immediately below, exactly at and above expiry. Try renew, recover and stale completion. Check the previous owner cannot seal a later attempt. Distinguish stopped renewal from stopped provider work.
- For notifications use a fake HTTP callback. Disable a subscription during send, then return success and failure separately. For retries advance a fake clock or update only the due timestamp. Preserve attempt count and status. Check both persisted and returned counts.
- For recovery, choose one real boundary, such as after staging but before rename, after a business receipt but before metadata completion, or after response commitment but before transport delivery. Use owned temporary files and a dedicated test process only. Restart against the same fixture. Check one logical outcome, durable replay and no duplicate irreversible effects. An exception injected before commit does not simulate power loss.
- For migrations, use a disposable copy with synthetic old data. Confirm the selected Alembic URL before any migration. Compare fresh and upgraded schema, restart twice, verify active and terminal records and run SQLite integrity and foreign-key checks. Never downgrade a user's database.

## Performance and lifecycle

- Record input size, selectivity, payload distribution, cache state, concurrency, warmup and repeat count. Start with operation counts at N and 2N. Capture plans for realistic predicates and bound parameters, including before and after ANALYZE only on disposable data. Include index maintenance and migration cost.
- For lock contention use separate threads on the same adapter. Signal after checkout, then measure read, claim and heartbeat waits independently. Record actual lock holders and elapsed time. An injected sleep demonstrates serialization only. A deadlock requires a wait cycle or comparable evidence.
- Compare baseline and candidate with the same fixture and output assertions. Report medians for small probes. For a sustained workload include throughput, tail latency with adequate samples, memory, WAL growth, backlog and deadline misses. Separate Python allocations from RSS and SQL time from endpoint latency.
- Sweep, detach, cancel and restart twice. Check subscriber counts, log accounting maps, temporary files, worker handles and retained rows return to the expected baseline. Test disconnect before the first frame and mid-frame. Verify replay IDs across multiple page boundaries.

## Evidence and closure

Use reproduced, measured, inspected, suspected or unverified. Note the narrowest layer observed and list any inference separately. Rank by consequence, affected users, recoverability and exposure. P1 covers incorrect or lost durable outcomes and material boundary failures. P2 covers bounded functional or availability problems. P3 covers smaller resilience or maintainability improvements. Flag urgent active data loss immediately. A performance opportunity can remain unranked until a workload shows material cost.

For a fix, reproduce the original issue on a safe baseline when available, show the corrected outcome and exercise a neighboring failure case. If the old baseline is unavailable, state that limitation. For design proposals, name the measurable trigger that would justify their complexity.
