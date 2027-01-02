# Expressions and Functions

Tasks get values in two ways. **References** (`{"$ref": "..."}` objects) are always available and simply walk the run context. **dc1** is an optional, sandboxed expression language you enable per task with `settings.expression_language: "dc1"`; it adds string interpolation, arithmetic, logic and 80+ built-in functions. No `eval()` is used anywhere: references are dot-path lookups and dc1 is interpreted from a fixed grammar with strict limits.

```json
{ "settings": { "expression_language": "dc1", "expression_timezone": "Asia/Shanghai" } }
```

dc1-related task settings:

| Setting | Values | Meaning |
| --- | --- | --- |
| `expression_language` | `dc1` | Enables dc1 parsing for this task version. |
| `expression_timezone` | IANA name, default `UTC` | Time zone for `date.now()` and date arithmetic. |
| `expression_clock` | `run_start` (default), `node_start`, `scheduled` | Which instant `date.now()` reports. `scheduled` requires schedule-only triggers and reports the scheduled occurrence time. |
| `function_versions` | object | Pins plugin-provided functions to explicit versions, like methods. |

## 1. References (`$ref`) — always available

A `{"$ref": "path"}` object resolves to a value in the run context. The path must be a dot-separated string with no whitespace; segments match `[A-Za-z0-9_-]+`, and numeric segments index into arrays.

| Root | Reads | Notes |
| --- | --- | --- |
| `input` | Run input | Validated against the task `input_schema`. |
| `nodes` | Node results | `nodes.<node_id>.output` / `.error` / `.status`, including loop iteration subtrees. |
| `loop` | Loop scope | `loop.item`, `loop.index`, `loop.state` inside a loop body. |
| `parallel` | Parallel scope | Branch results around a `parallel.join`. |
| `subflow` | Subflow scope | Child-run results around a `subflow` node. |
| `run` | Run identity | Only `run.id` and `run.parent_id`. |

Rules enforced at publish time:

- A `$ref` object must contain **only** the `$ref` key.
- Unknown roots, empty segments and missing paths fail with `EXPRESSION_INVALID` / `CONTEXT_REF_NOT_FOUND` at runtime.
- `{"$secret": ...}` / `{"$artifact": ...}` objects are capability handles and pass through dc1 rendering untouched; only a literal handle at the same authored location keeps the capability.

## 2. Structured condition expressions (always available)

`condition.if`, `condition.case` and task validation use a small structured form. Operators come from a fixed whitelist and comparisons are strict — mixing types raises `EXPRESSION_TYPE_ERROR` instead of coercing.

```json
{ "operator": "gte", "left": { "$ref": "input.amount" }, "right": 100 }
```

| Kind | Operators |
| --- | --- |
| Binary | `eq`, `ne`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`, `contains`, `starts_with`, `ends_with` |
| Unary | `is_null`, `not_null` |
| Logical | `and`, `or` (take `operands` array), `not` (takes `operand`) |

Semantics worth knowing:

- `eq` / `ne` compare deeply and strictly; `bool` never equals `0` or `1`.
- `in` / `not_in` require an array on the right; `contains` works on strings (substring), arrays (member) and objects (key).
- `gt/gte/lt/lte` accept two numbers or two strings (lexicographic), nothing else.
- `condition.if` must evaluate to a boolean. `condition.case` evaluates `cases` in order against the subject and takes `default` when nothing matches.

## 3. dc1 syntax

Enable dc1 and any string containing `${...}` becomes a template. The engine parses the inside of `${...}` with a recursive-descent parser:

- **Values**: numbers, `'single'` or `"double"` quoted strings, `true`, `false`, `null`.
- **Roots**: bare names `input`, `run`, `nodes`, `loop`, `parallel`, `subflow`.
- **Access**: `input.order.customer.name`, optional chaining `input.order?.coupon`, array index `input.items[0]`, `nodes.query.output.length` (arrays and strings expose `.length`).
- **Operators**: `+ - * / %`, comparisons `< <= > >= === !==`, logic `&& ||`, nullish `??`, unary `-` and `!`, ternary `cond ? a : b`, parentheses.
  - `===` / `!==` are strict and only work on scalars; `+` also concatenates strings; `??` falls back on `null` or missing.
- **Literals**: lists `[1, 2, 3]` and objects `{"a": 1}`.
- **Calls**: `Math.max(input.a, input.b)`, `date.now()`, family functions `string.toUpperCase(s)`, and receiver style on values: `input.name.toUpperCase()`, `input.items.length` style access, `input.tags.join(', ')` — any `array.*` / `string.*` / `date.*` function can be called as a method on its first argument (except `range`, `now`, `parse`, `fromTimestamp`).

Rendering rules:

- `"Total: ${input.amount}"` — multiple pieces are stringified and joined; a **whole-string** template with a single expression keeps the expression's type (number, boolean, object...), so conditions can be written as plain strings like `"${input.amount > 0}"` with all the logic inside the braces.
- Objects and lists are rebuilt key by key; if any nested expression fails with a *missing value* the node fails with `CONTEXT_REF_NOT_FOUND` listing every missing path at once.

### Where dc1 applies

Anywhere a value is resolved at runtime when the task has dc1 enabled: method `inputs`, Response node bodies, `end.output_mapping` values, `condition.if` / `condition.case` (a string predicate, or per-case `condition` strings), and extended `loop` conditions and `update_state` fields.

### Copy-ready dc1 examples

```json
{ "greeting": "Hello ${input.customer?.name ?? 'guest'}" }
```

```json
{ "order_ref": "${string.toUpperCase(string.slice(input.order_id, 0, 2))}-${run.id}" }
```

```json
{ "total": "${decimal.format(array.sum(input.items[*].amount) ?? 0, 2)}" }
```

```json
{ "label": "${input.amount >= 100 ? 'review' : 'auto'}" }
```

```json
{ "created": "${date.format(date.now(), 'YYYY-MM-DD HH:mm')}" }
```

```json
{ "slug": "${string.replaceAll(string.toLowerCase(input.title), ' ', '-')}" }
```

```json
{ "first_tag": "${input.tags[0] ?? 'none'}" }
```

A dc1 `condition.if` (the whole string must evaluate to a boolean):

```json
{
  "node_id": "check",
  "node_type": "condition.if",
  "config": { "expression": "${input.amount > 0 && input.currency === 'CNY'}" }
}
```

A dc1 `condition.case` — each case carries a `condition` string instead of `operator`/`value`:

```json
{
  "node_id": "bucket",
  "node_type": "condition.case",
  "config": {
    "cases": [
      { "case_id": "vip",    "condition": "${input.amount >= 5000}" },
      { "case_id": "normal", "condition": "${input.amount >= 100}" }
    ],
    "default": true
  }
}
```

A dc1 loop with state (`while` mode checks before entry and after each update; `do_while` always runs once):

```json
{
  "node_id": "countdown",
  "node_type": "loop",
  "config": {
    "mode": "while",
    "condition": "${loop.state.remaining > 0}",
    "initial_state": { "remaining": 3, "collected": [] },
    "update_state": {
      "remaining": "${loop.state.remaining - 1}",
      "collected": "${array.concat(loop.state.collected, [loop.state.remaining])}"
    },
    "max_iterations": 10
  }
}
```

## 4. Built-in function catalog

`GET /api/v1/functions` lists the live catalog with parameter schemas for your instance (the Console → Functions page renders it too). Signatures below are grouped by family — for per-function semantics and verified examples see the [Built-in functions reference](functions_reference.md).

### Math & numbers

| Function | Purpose |
| --- | --- |
| `Math.abs(v)`, `Math.ceil(v)`, `Math.floor(v)`, `Math.round(v)` | Rounding and absolute value. |
| `Math.max(v, ...values)`, `Math.min(v, ...values)` | Extremes over scalars. |
| `decimal.round(v, places)`, `decimal.format(v, places)` | Money-safe rounding and fixed-format strings. |
| `convert.toInteger(v)`, `convert.toFloat(v)`, `convert.toDecimal(v)`, `convert.toBoolean(v)`, `convert.toString(v)` | Type conversion. |

### Strings

`string.trim(v)` · `trimStart` · `trimEnd` · `toUpperCase` · `toLowerCase` · `includes(v, search)` · `startsWith` · `endsWith` · `indexOf(v, search)` · `slice(v, start, end)` · `replace(v, search, replacement)` · `replaceAll` · `split(v, separator)` · `concat(text, parts)` · `padStart(text, length, padding)` · `padEnd` — all also callable in receiver form, e.g. `input.name.trim().toUpperCase()`.

### Arrays

`array.first(v)` · `last` · `slice(v, start, end)` · `concat(list, other)` · `flat(v)` · `includes(v, search)` · `join(list, separator)` · `unique(v)` · `distinctBy(list, path)` · `pluck(list, path)` · `sortBy(list, path, direction)` · `groupBy(list, path)` · `chunk(list, size)` · `range(start, stop, step)` · `sum(v)` · `avg(v)` · `min(v)` · `max(v)`.

Example — top 3 amounts: `"${array.pluck(array.sortBy(input.items, 'amount', 'desc'), 'amount')}"` then `array.slice(..., 0, 3)`.

### Objects

`object.keys(v)` · `values` · `get(object, path, default?)` · `has(object, path)` · `merge(object, other)` · `pick(object, keys)` · `omit(object, keys)` · `object.mapFields(data, rules)` — `mapFields` applies a mapping object (same shape as `core.json_transform`'s `mapping`) inside an expression.

### Dates

`date.now()` · `date.parse(value, format)` · `date.format(value, format)` · `date.add(date, amount, unit)` · `date.diff(date, other, unit)` · `date.startOf(date, unit)` · `date.endOf(date, unit)` · `date.toTimezone(date, zone)` · `date.timestamp(value)` · `date.fromTimestamp(value)` · `convert.toDate(value, format)`.

Format tokens: `YYYY MM DD HH mm ss SSS Z` (e.g. `'YYYY-MM-DD HH:mm'`). All date operations use `expression_timezone` and the `expression_clock` instant.

### Values, text encoding, regex

| Function | Purpose |
| --- | --- |
| `value.isMissing(v)`, `value.isNull(v)`, `value.isEmpty(v)`, `value.isBlank(v)`, `value.typeOf(v)`, `value.coalesce(v, ...values)` | Null/missing handling and type inspection. |
| `JSON.parse(s)`, `JSON.stringify(v)` | JSON round-trip. |
| `base64.encode/decode(v)` | Text base64. |
| `url.encode/decode(v)`, `url.parse(v)`, `url.buildQuery(v)`, `url.parseQuery(v)` | URL handling. |
| `html.escape(v)` | HTML escaping. |
| `regex.test(text, pattern)`, `regex.extract(text, pattern, group?)`, `regex.matchAll(text, pattern)`, `regex.replace(text, pattern, replacement)` | Regex via a timeout-protected engine (0.05s per call, patterns ≤ 512 bytes). |

## 5. Plugin functions

Plugins may contribute expression functions the same way they contribute methods: the function is registered under `function_id` + version, listed by `GET /api/v1/functions`, referenced from tasks, and pinned by `function_versions` in task settings. Uninstalling or disabling the provider marks it unavailable for new validation and new runs; frozen runs keep the pinned version (see [Mechanics and Q&A](mechanics.md)). The Plugin Builder "Definitions → Functions" section generates the package scaffolding — see [Plugin development](plugin_dev.md).

## 6. Limits and errors

| Limit | Value |
| --- | --- |
| Expression source length | 8,192 characters |
| Tokens per expression | 1,024 |
| Nesting depth | 32 |
| Evaluation budget per node | 100,000 units (scaled by data sizes) |
| Regex deadline | 0.05 s per call; subject ≤ 65,536 bytes |
| String / result size | 1 MiB |

Related error codes: `EXPRESSION_INVALID` (syntax, unknown operator), `EXPRESSION_TYPE_ERROR` (strict-comparison mismatch), `CONTEXT_REF_NOT_FOUND` (missing path), `EXPRESSION_LIMIT_EXCEEDED`, `FUNCTION_NOT_FOUND`, `FUNCTION_ARGUMENT_INVALID`, `EXPRESSION_VALUE_INVALID`.

## 7. Debugging expressions

- **Choosing the value source**: use a literal Value for constants, `$ref` to pass an existing field unchanged, or an expression to compute one. Authoring an expression in the Console's editor enables dc1 for the task automatically.
- **Try it in a task**: enter an expression on a method input (e.g. `string.trim(input.message)`), preview it in the JSON editor's Expressions panel — sample input `"  SKU-123  "` should return `"SKU-123"` — then publish and run to see the value flow through. In JSON, wrap expressions once as `"${string.trim(input.message)}"`; a reference object looks like `{"$ref":"input.message"}`.
- **`now()` is shorthand for `date.now()`.**
- **Check the context**: a branch may have skipped an upstream node — inspect the relevant node output or pick a recorded attempt under Runs. Inside loops verify `loop.item` / `loop.index`. Time-dependent values depend on the task time zone; pass an ISO instant with offset when previewing. Missing paths produce `CONTEXT_REF_NOT_FOUND`.

## 8. Preview before you publish

The developer tools API evaluates expressions against sample data without running a workflow:

```bash
curl -s http://127.0.0.1:8000/api/v1/developer-tools/preview \
  -H 'Authorization: Bearer '"$ENGINE_ADMIN_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"expression": "${decimal.format(input.amount, 2)}",
       "context": {"input": {"amount": 1234.5}},
       "settings": {"expression_language": "dc1"}}'
```

See [Developer tools API](developer-tools.md) for the full preview and inspect endpoints.
