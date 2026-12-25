---
name: duracron-review
description: Review DuraCron engine changes or the whole project for correctness, requirement gaps, architectural growth, SQLite contention, recovery, maintainability and performance. Use for project audits, focused investigations, release readiness and rechecking findings in document 22. Ordinary feature implementation does not require this review.
---

# DuraCron engineering review

Report what can fail, what costs unnecessary work, what remains unverified and how to close each material gap. Answer in the user's language. Keep repository artifacts in English.

## Select the scope

Find the engine root containing app/engine.py, tests and alembic. In the standard checkout the workspace contains AGENTS.md, .workbuddy/memory/MEMORY.md, requirements/ and the nested duracron Git repository. Read the guidance and memory, especially the architecture boundaries. Use the engine root for commands below. If the sibling requirements are unavailable, report the missing evidence and continue code review without declaring compliance.

- **Whole project:** survey each family in [review matrix](references/matrix.md), prioritize externally visible outcomes and select deep probes from the highest-risk paths. Record sampled and untouched areas.
- **Change review:** identify the requested base, staged, unstaged and relevant new files. Trace each changed invariant through callers, persistence, consumers, migration and rollback. Distinguish introduced regressions from pre-existing issues.
- **Focused investigation:** select the relevant matrix rows and [probe recipes](references/probes.md). Follow adjacent paths only where necessary to test the hypothesis.
- **Recheck:** locate the previous finding by stable ID, recover its fixture and expected outcome, repeat it on current code and test a nearby boundary. Record reproduced, resolved, partial, superseded or unverified. A changed line number or green suite alone cannot close an issue.

Default scope excludes the Debugger, its test runner and official plugin packs unless the user includes them. Retain engine-side SDK, generic plugin lifecycle, bundle processing and draft Run admission. Respect narrower user scope. Review requests alone do not authorize editing application code, adding dependencies, changing live databases, posting external traffic or rewriting prior reports.

## Establish evidence

1. Run `python3 .agents/skills/duracron-review/scripts/inventory.py` for a read-only starting point. Pass `--root PATH` from another checkout. Check Git status and diff separately. The inventory includes untracked Python files and reports parse failures. File and function lengths prioritize reading only.
2. Use the authoritative specification 04 over conflicting 01-03 clauses. Follow later explicit overrides and separate proposed, deferred and excluded work. Read relevant acceptance clauses and implementation, not just headings. Treat 22 as prior observations. Classify new documents by content. For each sampled clause record source, expected result, implementation, actual assertion or probe, and disposition.
3. Trace a real operation from entry to durable effects and external result. Name the authoritative decision, transaction owner, competing writer and recovery reader. Compare sibling implementations. Check whether host routing or a plugin already provides the requested capability before recommending a new engine abstraction.
4. Try to disprove each serious finding. Inspect enclosing guards, constraints, actual configuration and status checks. Use a positive control and an edge case. Prefer small isolated probes. [Probe recipes](references/probes.md) cover baseline tests, deterministic races, SQL plans, restart points and performance measurement. For an initial local check of statistics, logging and scheduler decisions use `.venv/bin/python .agents/skills/duracron-review/scripts/probe.py` after inspecting the checkout. This executes project code with temporary storage and without worker startup.
5. Separate observable behavior from source inference. Record method-only, API, real socket and process-restart evidence distinctly. When permissions or dependencies block a probe, identify the exact untested guarantee. Do not extrapolate fixture timings to production.

## Deliver and recheck

Use [the report layout](assets/report.md) for written reviews. Lead with the most consequential findings and specific file/symbol references. For a short answer use only relevant sections. Keep correctness failures, implementation costs, requirement coverage and architectural risks distinct. Link repeated causes to one ID. Do not count warnings, file sizes or missing tests as bugs.

If asked to update the ongoing assessment, locate requirements/22_*.md, preserve existing IDs and unaffected sections, update stale claims with the new baseline and verify links. For a new document follow the user's destination. Otherwise report in chat. State what changed, what was tested, which checks were skipped and any assumptions. Check the final diff against the initial working tree, including untracked artifacts.
