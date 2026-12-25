# Review 23 development handoff

**HOLD**. These are working-tree checks on macOS arm64, CPython 3.12.16 and SQLite 3.54.1. No candidate commit, tested Linux image, approval or deployment is implied. The release contract and blank register remain in the sibling [23](../../requirements/23_Requirements_Gap_Audit_and_Remediation_Plan.md) and [23A](../../requirements/23A_Release_Acceptance.md) files.

## Changes and operator actions

- D1. Follow [work volume preflight](deployment.md#work-volume-and-upgrade-preflight) before starting the new version. Keep the old service stopped. After checking host processes, run `python -m scripts.review23_preflight PREVIOUS_CONTAINER --destination /app/data --host-processes-cleared` for the dedicated volume. Save the checks in D1/restart.md. This read-only inventory cannot prevent concurrent starts. The deployment supervisor must serialize starts and mount changes.
- D5. The twelve limits in [deployment](deployment.md#stream-limits) apply to validation, publication, imports and live traffic. Review environment values including empty strings before upgrading. Only the two container switches are shell-owned.
- D3. New function packages require schema-compatible examples and explicit errors. Existing partial providers remain usable. See [function discovery](api.md#function-discovery-and-upgrades). All 86 built-ins have executable examples. The local legacy fixture intentionally lacks errors and examples. No field inventory of an operator's actual packages has been made.
- D2. Install [response kit 1.1.0](response_kit_walkthrough.md) alongside existing providers. Review the trusted template seed before applying it. Compare page and report with the same public title. Real proxy checks are Q1 C01 and C02.
- D4. [Loop semantics](architecture.md) include conditional dc1 loops. The validator accepts an inner loop's done edge returning to its nearest loop. A crash test kills the process on both sides of the nested return checkpoint and checks both iterations, state, execution identities and the single downstream job.
- No new schema revision. Preserve metadata, business store, files, interrupted work and key references together before upgrading. Never downgrade a live generation.

## Reproducible checks

Use an isolated checkout and a disposable data directory. In the engine root run each command independently, saving separate stdout, stderr and exit status. Keep assertions enabled.

```sh
export CODEBUDDY_SAFE_DELETE_ENABLED=0
.venv/bin/python -m pytest -q --basetemp="$(mktemp -d)" tests/test_review22*.py tests/test_alembic.py tests/test_http_modes.py tests/test_http_socket.py
.venv/bin/python -m pytest -q -ra --durations=10 --basetemp="$(mktemp -d)"
git diff --check
```

On 2026-12-25 the focused suite passed 151 tests in 19.28 seconds. The independent full run passed 439 in 49.61 seconds with one warning from the intentional duplicate ZIP member in test_upload_rejects_empty_corrupt_and_unsafe_zips. Both commands exited 0. The diff check passed. A fresh Alembic head scan returned [] with exit 0. The missing database check exited 2 without creating a database. The rebuilt example archive matched all ten source files.

For M, checkpoint and seal the source databases before C opens any copy. Use `python -m scripts.review23_inventory v2=PATH2 v5=PATH5 v8=PATH8` to export M/inventory.json. On each newly upgraded copy, set ENGINE_DATABASE_URL and run `python -m scripts.review23_catalog` before installing anything. Keep the exit code even for empty output. Compare with `python -m scripts.review23_inventory v2=PATH2 --compare M/inventory.json UPGRADED_PATH SCAN_JSON EXIT_CODE` for each label. QA must independently verify sealed bytes, hashes and principals. Local migration tests use synthetic fixtures at 0002, 0005 and 0008 with two upgrades and two restarts.

For X1, use the offline command in deployment.md. On a fresh 50000-row fixture the bounded statistics estimated 401 rows per status. Analyzing the partial index alone still produced a temporary sort. The tool records that intermediate plan and conditionally analyzes ix_runs_status offline. The subsequent plan used ix_runs_retention without sorting, including after reopening, with identical first 200 IDs. Confirm this additional maintenance step on the target build.

For BC run `python -m scripts.review23_pairs B_CHECKOUT C_CHECKOUT NEW_OUTPUT_DIRECTORY` on the frozen host. Both arms use the driver checkout's instrumentation with their own engine modules. Trial zero is warmup. Preserve raw files even on failure. One local exploratory 50000-history pair using the same snapshot completed 60 Runs in each arm. It showed higher candidate submit and claim latencies during concurrent testing. A later change avoids a database read for missing work directories. Neither this single pair nor historical results qualify the changed tree.

For X2 a disposable 20000-row insert took 112.848 ms without the three indexes and 143.243 ms with them. Main bytes were 4231168 and 5947392. WAL bytes were 4948152 and 6653832. Retain the existing indexes pending owner review. For X3 the N=100 sibling case used 2 passes and 200 lookups. The sequential case used 101 passes and 5150 lookups. It remains quadratic. Run the r12_r13_plans and p6_replay functions in scripts/review22_benchmark.py to repeat. Both cost decisions require signatures.

## Remaining Linux gates

- B01 uses `tests/test_http_socket.py::test_first_chunk_control`. Run with REVIEW23_BUFFERING unset, then off and on using a pinned local nginx executable. Capture pytest output with -s including nginx -T and the monotonic trace. Buffering on is a control. The socket test uses a separate acknowledgement socket and 64 bytes in the first write.
- Q3 uses `python -m scripts.review23_soak` with the development dependencies on an isolated Linux QA host. Capture output externally. The two load periods are 900 and 6300 seconds. Check helper contention, renewals, reader traces and both idle windows. Local short raw and SSE client exercises do not establish a capacity bound.
- Q4 and D03 kill barriers are in tests/test_review23_crash.py. For actual full-disk and permission trials use the separate Linux harness below once per case, only with a disposable non-root image. It checks the mount before filling it. The output and exit codes must stay outside the container. Treat a masked fault as a failed trial.

```sh
for case in stream intent ack denied
do
  docker run --rm --network none --cap-drop ALL --security-opt=no-new-privileges \
    --tmpfs /fault:rw,nosuid,nodev,noexec,size=256m,mode=0777 \
    -v "$PWD/tests:/qa:ro" -e PYTHONPATH=/app --entrypoint python \
    "$IMAGE_DIGEST" /qa/review23_faults.py "$case" >"$case.out" 2>"$case.err"
  echo "$?" >"$case.exit"
done
```

## Release exclusions and evidence gaps

The available Git baseline is cab5958ab043c0bad9cbf6856517ca1e65bb2f7b. The sibling historical archive was absent. Local branches and stashes provided no verified pre-remediation manifest. H remains unverified. No custodian response or signed gap is available.

Two clean build attempts stalled during Docker Hub base-layer transfer and were cancelled. No image was published. Required outstanding work includes a frozen target, verified signing identities, per-ID 22 and 21 evidence, real Nginx and browser checks, vulnerability scans and triage, restore and reconciliation, full BC trials, Linux soak, constrained-volume trials, and signed decisions. Re-run all gates on the exact candidate. The current working tree and local development results cannot authorize release.
