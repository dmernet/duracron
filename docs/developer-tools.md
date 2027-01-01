# Developer Tools API

The optional management router in `app/developer_tools/` supports authoring, validation and diagnosis. It requires no new database tables or changes to the execution, scheduling or recovery protocols.

## Discovery and deployment

Enabled by default. Set `ENGINE_DEVELOPER_TOOLS=false` and restart the engine to disable the module. A disabled module is neither imported nor registered at startup. Deploy an updated image when using containers. Check `GET /api/v1/meta` for `data.features.developer_tools` and reconnect after changes. The existing function catalog, version comparison and saved-node tests remain available. The router uses the normal management authentication and `success`, `data` and `error` envelope. See the developer-tools section of `/docs`.

Prefix the following paths with `/api/v1/developer-tools`. Send JSON for POST requests. Unknown top-level fields are rejected. Supply one definition source, either `definition` or the pair `task_id` and `version`. Operations using a definition other than validation first check it as a draft.

| Method | Path | Purpose |
|---|---|---|
| GET | `/functions?q=trim` | Search descriptors. Returns items, total, parameters, signature and preview_supported. |
| POST | `/inspect` | Supply a definition source and node_id for topology and field suggestions. |
| POST | `/validate` | Choose draft or publish mode. Default is publish. Check data.valid and errors, including field, node_id, code and hint. Malformed requests and missing versions use HTTP errors. |
| POST | `/preview` | Evaluate expression, template or selected node configuration without invoking a method. |
| POST | `/node-test` | Call a single method with execute=true, optional inputs, context, instant and allow_side_effects. |
| GET | `/runs/{run_id}/context?execution_id=…` | Retrieve recorded data, execution details, definition hash and clock candidates. |
| GET | `/runs/{run_id}/diagnostics` | Inspect active nodes, waits, retries, first failure, parent, response and background status. |
| GET | `/tasks/{task_id}/versions/{version}/impact?against=1.0.0` | Inspect dependencies, bindings and changes from a baseline. |

## Preview an expression

This local example assumes management authentication is disabled. Supply the usual authorization header when required.

```sh
curl -sS http://localhost:8000/api/v1/developer-tools/preview \
  -H 'Content-Type: application/json' \
  -d '{"expression":"string.trim(nodes.order.output.code)","context":{"nodes":{"order":{"output":{"code":"  A-102  "}}}},"schema":{"type":"string"},"field":"config.inputs.message","timezone":"Asia/Shanghai","instant":"2027-01-01T00:30:00+08:00"}'
```

Expect `data.value` to equal A-102, type string, matches_schema true and executed false. The field identifies a diagnostic location. It does not specify a write destination. Static references can include paths skipped by short-circuit evaluation.

- Expressions accept a bare value or a complete `${…}` wrapper. Standalone evaluation uses dc1. A supplied definition must enable dc1 for expression evaluation.
- A template accepts JSON, literal values, `{"$ref":"input.order_no"}` and dc1 templates. Without dc1, ordinary strings retain their literal meaning.
- The context roots input, nodes, loop, parallel, subflow and run must be objects. Missing fields follow the reference or optional-access semantics. Preview never queries historical data automatically.
- The time zone defaults to the task setting or UTC. Supply an offset-aware ISO 8601 instant. The default is now except for the scheduled clock, which requires an explicit instant. For historical samples select the matching run_start, scheduled or node_start clock. The recorded node start is an approximation for expression timing.
- An optional schema returns schema_errors and matches_schema. A null match indicates that no schema was supplied or inferred. Sample validation cannot establish correctness for all possible inputs.
- Built-ins use the dc1 evaluator. Plugin functions require explicit execution. Preview retains secret and artifact descriptors without resolving them. Materialized method inputs can differ.

## Inspect fields

```json
{"task_id":"if_case_routing","version":"1.0.0","node_id":"check_amount"}
```

POST this body to inspect for an existing task with a valid graph. An always reference is structurally visible. Conditional paths may be absent. An unknown type indicates insufficient schema information. Paths use dc1 member syntax, including brackets for special characters. Do not assume these are valid $ref strings. The used_references list includes statically identifiable paths in both forms.

Upstream and downstream dependencies exclude loop return edges. Branch-private nodes are excluded after a join. Use the loop output after leaving its body. Dynamic fields and some parallel or subflow values may need manual input. For incomplete graphs use draft validation.

## Preview before testing an unsaved method

POST the following to preview.

```json
{
  "definition": {
    "task_id":"editor_sample","version":"1.0.0","name":"Editor sample",
    "entry_node_id":"start","trigger_types":["api"],
    "settings":{"expression_language":"dc1"},
    "nodes":[
      {"node_id":"start","node_type":"start","config":{}},
      {"node_id":"log","node_type":"method","config":{
        "method_id":"core.log","method_version":"1.0.0",
        "inputs":{"message":"${string.trim(input.name)}"}
      }},
      {"node_id":"end","node_type":"end","config":{}}
    ],
    "edges":[{"source":"start","target":"log"},{"source":"log","target":"end"}]
  },
  "node_id":"log",
  "context":{"input":{"name":"  Ann  "}}
}
```

Expect data.value.message to be Ann. To actually invoke core.log, send the body to node-test with `"execute":true`. Optional inputs replace configured inputs. Method resolution, timeouts, logging and output processing follow node-test behavior. Methods declaring side effects require the boolean allow_side_effects=true. External changes cannot be rolled back. No task version or Run is created. Node-test auditing remains active and identifies unsaved_definition. Inspect data.status and data.error.

If and Case previews return the selected port and target. A for_each preview includes count, the first 20 items at most and an initial sample. While and do_while previews determine entry only. No loop body executes. Subflow and end support explicit mappings. Use template for other fields.

## Recorded samples and diagnostics

1. Select an execution_id from `/runs/{run_id}/nodes`. One node may have multiple iterations.
2. Check the version and definition_hash. Send data.context to preview. A selected attempt limits output to successful executions already complete at its creation and visible in the relevant scopes. Omitting the execution ID returns successful root outputs.
3. Review warnings. Checkpoints may supply loop.index and loop.item. Missing input, mutable state, failed outputs, cross-branch visibility and earlier attempts may be impossible to reconstruct.
4. Diagnostics can list several simultaneous waits. next_retry_at applies only to pending work identified as a retry. Response commitment and terminal status are independent. first_failure describes the earliest recorded failure.

## Version impact and boundaries

Only saved versions support impact. Bindings include enabled and disabled routes and schedules, and direct subflow references in draft or published parents. A false matches_target indicates a different pin. Load parent scans on demand. A missing against yields a null diff. No binding changes automatically.

The module offers no execution to an arbitrary node, arbitrary recovery or branch replay. Disabling it leaves normal runs unaffected.

```sh
python -m pytest -q tests/test_developer_tools.py tests/test_run_ops.py tests/test_introspection.py
```
