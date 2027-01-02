# Built-in Functions Reference

The complete catalog of the 86 built-in dc1 functions provided by provider `core` (version `1.0.0`) — every function documented with its signature, return type, semantics and **executable examples verified against a live instance**. These functions are pure and deterministic — no I/O, no engine access — and are evaluated inline wherever dc1 expressions run: method inputs, structured conditions, response bodies and templates. For syntax (`${...}`, `$ref`, optional chaining) see [Expressions and Functions](functions_expressions.md); for live metadata call `GET /api/v1/functions`.

## Conventions

- **Types** follow JSON plus two extensions: `number` (integers and floats) and `decimal` (exact decimal, used by the decimal/convert families; stringifies to its exact value).
- **Optional arguments** are marked `?`; **variadic** arguments are marked `...`.
- **Paths** (`path` arguments) are dot strings (`"a.b"` or `"items.0.name"` — numeric segments index into arrays).
- **Limits** (enforced with `EXPRESSION_LIMIT_EXCEEDED`):

| Limit | Value |
| --- | --- |
| Array length | ≤ 10,000 elements |
| String results (`join`, `padStart/padEnd`, `replace/replaceAll`, `split` fan-out) | ≤ 1 MiB |
| Regex pattern / subject | ≤ 512 bytes / ≤ 64 KiB, 50 ms match budget, ≤ 1,000 matches |
| Date format string | ≤ 256 chars, only `YYYY MM DD HH mm ss SSS Z` tokens, no literal letters |
| `object.mapFields` | rows × rules ≤ 100,000 |
| JSON objects | duplicate keys rejected on parse |



## JSON

Two functions for the JSON text boundary.


### `JSON.parse(value)`

Returns `any`. Parse a JSON string. Duplicate object keys are an error; nested structures must stay valid JSON.

- `JSON.parse("1")` → `1` — Turn a numeric string from an upstream API into a real number
- `JSON.parse("{\"order_id\": \"A-1024\", \"qty\": 2}")` → `{"order_id": "A-1024", "qty": 2}` — Decode a JSON object payload carried inside a string field
- `JSON.parse("[\"red\", \"green\"]")` → `["red", "green"]` — Decode a JSON array
- `JSON.parse("\"hello\"")` → `"hello"` — Decode a JSON string — the quotes are part of the input

### `JSON.stringify(value)`

Returns `string`. Serialize to compact JSON text (no spaces; `NaN`/`Infinity` are rejected).

- `JSON.stringify({"run_id": "r_1", "ok": true})` → `"{\"run_id\":\"r_1\",\"ok\":true}"` — Serialize a node output so it can be embedded in a log message
- `JSON.stringify([1, "x"])` → `"[1,\"x\"]"` — Serialize an array
- `JSON.stringify("1")` → `"\"1\""` — Strings get quoted — useful to tell `"1"` and `1` apart when debugging
- `JSON.stringify({"sku": "S-1", "delta": -1})` → `"{\"sku\":\"S-1\",\"delta\":-1}"` — Produce a stable JSON body for an HTTP request built later

## Math

Basic numeric helpers.


### `Math.abs(value)`

Returns `number`. Absolute value.

- `Math.abs(-7)` → `7` — Normalize a signed stock delta to a movement quantity
- `Math.abs(3.5)` → `3.5` — Distance of a temperature from zero
- `Math.abs(0)` → `0` — Zero stays zero

### `Math.ceil(value)`

Returns `integer`. Round up.

- `Math.ceil(1.2)` → `2` — Pages needed for 1.2 screens worth of items — always round up
- `Math.ceil(-1.2)` → `-1` — Negative values round toward zero
- `Math.ceil(2)` → `2` — Integers pass through

### `Math.floor(value)`

Returns `integer`. Round down.

- `Math.floor(1.8)` → `1` — Whole units completed out of a partial run
- `Math.floor(-1.2)` → `-2` — Negative values round away from zero
- `Math.floor(5)` → `5` — Integers pass through

### `Math.round(value)`

Returns `integer`. Round half **up** (`floor(v + 0.5)`).

- `Math.round(2.5)` → `3` — Round a rating for display: .5 breaks upward
- `Math.round(2.4)` → `2` — Below the half point rounds down
- `Math.round(-2.5)` → `-2` — Negative halves go up toward zero, unlike school rounding
- `Math.round(2)` → `2` — Integers pass through

### `Math.max(value, ...values)`

Returns `number`. Largest argument.

- `Math.max(1, 9, 3)` → `9` — Pick the highest of several bid amounts
- `Math.max(-4, -1)` → `-1` — Works with negatives
- `Math.max(7)` → `7` — Single argument passes through

### `Math.min(value, ...values)`

Returns `number`. Smallest argument.

- `Math.min(1, 9, 3)` → `1` — Pick the cheapest of several quotes
- `Math.min(-4, -1)` → `-4` — Works with negatives
- `Math.min(7)` → `7` — Single argument passes through

## array

Operate on arrays of at most 10,000 elements. Aggregations (`sum`, `avg`, `min`, `max`) require all-numeric elements; path arguments use dot strings with numeric segments indexing arrays.


### `array.avg(value)`

Returns `number`. Arithmetic mean; empty array → `null`.

- `array.avg([10, 20, 30])` → `20.0` — Average order value across a batch
- `array.avg([2, 3])` → `2.5` — Non-integer means keep decimals
- `array.avg([])` → `null` — Empty input yields null so you can branch with condition.if

### `array.chunk(list, size)`

Returns `array`. Split into consecutive chunks of `size` (must be a positive integer).

- `array.chunk([1, 2, 3, 4, 5], 2)` → `[[1, 2], [3, 4], [5]]` — Batch 5 items into pages of 2 for APIs with size limits
- `array.chunk([1, 2], 2)` → `[[1, 2]]` — A perfect fit produces one full chunk
- `array.chunk([], 3)` → `[]` — An empty list produces no chunks

### `array.concat(list, other)`

Returns `array`. Append `other` to `list`.

- `array.concat([1, 2], [3])` → `[1, 2, 3]` — Merge two result lists before a single downstream call
- `array.concat([], ["x"])` → `["x"]` — Append to an empty list
- `array.concat([1], [2, [3]])` → `[1, 2, [3]]` — Arrays nest as single elements — flatten afterwards if needed

### `array.distinctBy(list, path)`

Returns `array`. Deduplicate by the value at `path`; first occurrence wins.

- `array.distinctBy([{"id": 1, "src": "a"}, {"id": 1, "src": "b"}, {"id": 2, "src": "c"}], "id")` → `[{"id": 1, "src": "a"}, {"id": 2, "src": "c"}]` — Keep one record per customer id, first seen
- `array.distinctBy([{"u": {"n": "a"}}, {"u": {"n": "a"}}], "u.n")` → `[{"u": {"n": "a"}}]` — Deduplicate by a nested path
- `array.distinctBy([{"v": 1}, {"v": 2}], "v")` → `[{"v": 1}, {"v": 2}]` — Already-unique input passes through unchanged

### `array.first(value)`

Returns `any`. First element, `null` if empty.

- `array.first([9, 8])` → `9` — Take the earliest of sorted events
- `array.first(["a", "b"])` → `"a"` — First element of a string array
- `array.first([])` → `null` — Empty input yields null — pair with value.isNull for guard branches

### `array.flat(value)`

Returns `array`. Flatten one nesting level.

- `array.flat([[1, 2], [3]])` → `[1, 2, 3]` — Flatten per-branch result lists into one list
- `array.flat([1, [2, [3]]])` → `[1, 2, [3]]` — Only one level is flattened — deeper nesting survives
- `array.flat([])` → `[]` — Empty input yields an empty array

### `array.groupBy(list, path)`

Returns `object`. Group elements into an object keyed by the (string) value at `path`.

- `array.groupBy([{"t": "a", "n": 1}, {"t": "b", "n": 2}, {"t": "a", "n": 3}], "t")` → `{"a": [{"t": "a", "n": 1}, {"t": "a", "n": 3}], "b": [{"t": "b", "n": 2}]}` — Group orders by type for per-type processing
- `array.groupBy([{"u": {"r": "x"}}, {"u": {"r": "x"}}], "u.r")` → `{"x": [{"u": {"r": "x"}}, {"u": {"r": "x"}}]}` — Nested key paths work
- `array.groupBy([], "t")` → `{}` — Empty input yields an empty object

### `array.includes(value, search)`

Returns `boolean`. Type-strict membership (`1` does not match `"1"`).

- `array.includes(["paid", "shipped"], "paid")` → `true` — Check a status is in an allow list before continuing
- `array.includes([1, 2], 3)` → `false` — Missing value is false
- `array.includes(["1"], 1)` → `false` — Type-strict: the string "1" is not the number 1

### `array.join(list, separator)`

Returns `string`. Join string elements with `separator` (result ≤ 1 MiB; elements must be strings).

- `array.join(["a", "b"], "-")` → `"a-b"` — Build a display string from tags
- `array.join(["1", "2"], ",")` → `"1,2"` — All elements must be strings — convert numbers first
- `array.join([], ",")` → `""` — Empty list yields an empty string

### `array.last(value)`

Returns `any`. Last element, `null` if empty.

- `array.last([1, 9])` → `9` — Latest entry of a time-ordered list
- `array.last(["a", "b"])` → `"b"` — Last of a string array
- `array.last([])` → `null` — Empty input yields null

### `array.max(value)`

Returns `number`. Largest element; empty array → `null`.

- `array.max([3, 1, 2])` → `3` — Peak load across samples
- `array.max([-5, -1])` → `-1` — Works with negatives
- `array.max([])` → `null` — Empty input yields null so empties can be routed away

### `array.min(value)`

Returns `number`. Smallest element; empty array → `null`.

- `array.min([3, 1, 2])` → `1` — Cheapest price across offers
- `array.min([-5, -1])` → `-5` — Works with negatives
- `array.min([])` → `null` — Empty input yields null

### `array.pluck(list, path)`

Returns `array`. Extract the value at `path` from every element (all must exist).

- `array.pluck([{"x": 1}, {"x": 2}], "x")` → `[1, 2]` — Pull ids out of a payload for a follow-up batch call
- `array.pluck([{"p": {"x": 1}}, {"p": {"x": 2}}], "p.x")` → `[1, 2]` — Nested paths work
- `array.pluck([{"x": "a"}, {"x": "b"}], "x")` → `["a", "b"]` — Element values may be any type

### `array.range(start, stop, step?)`

Returns `array`. Integers from `start` up to (excluding) `stop`; result ≤ 10,000.

- `array.range(0, 5)` → `[0, 1, 2, 3, 4]` — Generate loop indices without a node-side counter
- `array.range(1, 10, 3)` → `[1, 4, 7]` — Step through in strides of 3
- `array.range(3, 1)` → `[]` — Inverted bounds yield an empty array

### `array.slice(value, start?, end?)`

Returns `array`. Sub-array, `end` exclusive.

- `array.slice([1, 2, 3, 4], 1, 3)` → `[2, 3]` — Take the middle section — indexes 1 and 2
- `array.slice([1, 2, 3], 1)` → `[2, 3]` — Omitting `end` goes to the end
- `array.slice([1, 2, 3], -2)` → `[2, 3]` — Negative `start` counts from the tail

### `array.sortBy(list, path, direction?)`

Returns `array`. Sort by the value at `path`, `direction` is `"asc"` (default) or `"desc"`; keys must be all-numeric or all-string.

- `array.sortBy([{"a": 2}, {"a": 1}], "a")` → `[{"a": 1}, {"a": 2}]` — Sort orders by amount ascending (the default)
- `array.sortBy([{"a": 2}, {"a": 1}], "a", "desc")` → `[{"a": 2}, {"a": 1}]` — Newest-first with `"desc"`
- `array.sortBy([{"n": "b"}, {"n": "a"}], "n")` → `[{"n": "a"}, {"n": "b"}]` — String keys sort alphabetically

### `array.sum(value)`

Returns `number`. Sum; empty array → `0`.

- `array.sum([1, 2, 3])` → `6` — Total an order line amounts list
- `array.sum([0.5, 0.25])` → `0.75` — Decimals accumulate exactly
- `array.sum([])` → `0` — Empty input sums to 0 — handy for optional line items

### `array.unique(value)`

Returns `array`. Deduplicate by value and type.

- `array.unique([1, 1, 2])` → `[1, 2]` — Collapse repeated tags
- `array.unique([1, "1"])` → `[1, "1"]` — Type-strict: number 1 and string "1" are distinct
- `array.unique([])` → `[]` — Empty input passes through

## base64

Encode and decode UTF-8 text as base64 — handy for header values and simple payload wrapping.


### `base64.decode(value)`

Returns `string`. Decode strict base64 (invalid input is an error) from UTF-8.

- `base64.decode("aGVsbG8=")` → `"hello"` — Decode a token payload
- `base64.decode("YQ==")` → `"a"` — Round-trip a single character
- `base64.decode("5L2g5aW9")` → `"你好"` — Decode non-ASCII text encoded as UTF-8

### `base64.encode(value)`

Returns `string`. Base64-encode the UTF-8 bytes of the string.

- `base64.encode("hello")` → `"aGVsbG8="` — Encode for an HTTP Basic-style header value
- `base64.encode("a")` → `"YQ=="` — Single character pads to four base64 chars
- `base64.encode("你好")` → `"5L2g5aW9"` — Non-ASCII text encodes its UTF-8 bytes

## convert

Explicit type conversions. Conversions are strict: `toBoolean` only accepts booleans and exact `"true"`/`"false"`; `toInteger` refuses to truncate decimals.


### `convert.toBoolean(value)`

Returns `boolean`. Accepts a boolean or exactly `"true"` / `"false"`.

- `convert.toBoolean(true)` → `true` — Normalize a form field that may already be boolean
- `convert.toBoolean("true")` → `true` — Parse the string "true" from a query parameter
- `convert.toBoolean("false")` → `false` — Parse the string "false"

### `convert.toDate(value, format)`

Returns `string`. Parse a date string using the date tokens (`YYYY MM DD HH mm ss SSS Z`) into an ISO date-time string; no offset → instance clock time zone.

- `convert.toDate("1970", "YYYY")` → `1970-01-01T00:00:00+00:00` — Parse a bare year
- `convert.toDate("2026-03-14 08:30:00", "YYYY-MM-DD HH:mm:ss")` → `2026-03-14T08:30:00+00:00` — Parse a common log timestamp layout
- `convert.toDate("2026-03-14", "YYYY-MM-DD")` → `2026-03-14T00:00:00+00:00` — Parse an ISO-like date

### `convert.toDecimal(value)`

Returns `string`. Convert to an exact decimal (stays string-exact in mappings).

- `convert.toDecimal("1.10")` → `1.10` — Keep two-decimal money exact instead of float-rounded
- `convert.toDecimal(2.5)` → `2.5` — Numbers convert losslessly
- `convert.toDecimal(1)` → `1` — Integers convert to a bare decimal

### `convert.toFloat(value)`

Returns `number`. Convert to a float; non-finite input is an error.

- `convert.toFloat("3.14")` → `3.14` — Parse a numeric string from a form
- `convert.toFloat(2)` → `2.0` — Integers widen to float
- `convert.toFloat(-1.5)` → `-1.5` — Negative values pass through

### `convert.toInteger(value)`

Returns `integer`. Convert; the value must already be integral (no truncation).

- `convert.toInteger(5)` → `5` — Pass through an integer
- `convert.toInteger("7")` → `7` — Parse an integer string from config
- `convert.toInteger(5.0)` → `5` — A whole-number float converts exactly

### `convert.toString(value)`

Returns `string`. Stringify; booleans become `"true"` / `"false"`.

- `convert.toString(123)` → `"123"` — Stringify a number for concatenation with other strings
- `convert.toString(true)` → `"true"` — Booleans stringify in lowercase
- `convert.toString(-4)` → `"-4"` — Negative numbers keep the sign

## date

All `date` functions work on the instance clock: datetimes flow as ISO 8601 date-time strings, `date.now()` returns the engine's current time, and inputs without an explicit offset are interpreted in the clock time zone. Units accepted by `add` / `startOf` / `endOf`: `year`, `quarter`, `month`, `week`, `day`, `hour`, `minute`, `second`.


### `date.now()`

Returns `string`. Current clock time (also available as the `now()` shorthand).

- `date.now()` → `2027-01-02T14:15:39.040357+00:00` — Stamp an audit record with the processing time
- `date.now()` → `2027-01-02T14:15:39.040357+00:00` — Seed a window start for date.add / date.diff chains
- `date.now()` → `2027-01-02T14:15:39.040357+00:00` — Compare freshness by computing date.diff against an input timestamp

### `date.add(date, amount, unit)`

Returns `string`. Add `amount` (integer) of `unit`; `quarter` adds `3 × amount` months. Month-end dates clamp.

- `date.add("2026-01-01T00:00:00+00:00", 30, "day")` → `2026-01-31T00:00:00+00:00` — Trial expiry: +30 days
- `date.add("2026-01-31T00:00:00+00:00", 1, "month")` → `2026-02-28T00:00:00+00:00` — Month-end clamps: Jan 31 + 1 month lands on Feb 28
- `date.add("2026-01-01T00:00:00+00:00", 1, "quarter")` → `2026-04-01T00:00:00+00:00` — A quarter adds three months
- `date.add("2026-01-01T00:00:00+00:00", 90, "minute")` → `2026-01-01T01:30:00+00:00` — Minutes add exact clock time

### `date.diff(date, other, unit)`

Returns `integer`. Whole units between the two dates; `unit` is `hour`, `minute` or `second`.

- `date.diff("2026-01-02T00:00:00+00:00", "2026-01-01T00:00:00+00:00", "hour")` → `24` — Whole hours elapsed between two timestamps
- `date.diff("2026-01-01T01:30:00+00:00", "2026-01-01T00:00:00+00:00", "hour")` → `1` — Partial units truncate toward zero: 90 minutes is 1 whole hour
- `date.diff("2026-01-01T00:00:00+00:00", "2026-01-01T00:05:00+00:00", "minute")` → `-5` — Order swapped gives the negative difference

### `date.endOf(date, unit)`

Returns `string`. Last millisecond of the current `unit`.

- `date.endOf("2026-03-14T10:30:00+00:00", "day")` → `2026-03-14T23:59:59.999000+00:00` — End of the current day
- `date.endOf("2026-03-14T10:30:00+00:00", "month")` → `2026-03-31T23:59:59.999000+00:00` — End of the current month
- `date.endOf("2026-03-14T10:30:00+00:00", "year")` → `2026-12-31T23:59:59.999000+00:00` — End of the current year

### `date.format(value, format)`

Returns `string`. Format with tokens `YYYY MM DD HH mm ss SSS Z` (e.g. `"YYYY-MM-DD HH:mm:ss"`); literal letters are not allowed in the format.

- `date.format("2026-03-14T08:05:09+00:00", "YYYY-MM-DD HH:mm:ss")` → `"2026-03-14 08:05:09"` — Render a human-readable timestamp for a report
- `date.format("2026-03-14T08:05:09+00:00", "YYYY-MM-DD")` → `"2026-03-14"` — Date-only output for filenames
- `date.format("2026-03-14T08:05:09+00:00", "YYYY年MM月DD日")` → `"2026年03月14日"` — Non-letter literals (like 年/月/日) may appear verbatim

### `date.fromTimestamp(value)`

Returns `string`. Epoch seconds → clock-time-zone datetime.

- `date.fromTimestamp(0)` → `1970-01-01T00:00:00+00:00` — Convert a Unix timestamp from an upstream API
- `date.fromTimestamp(1770000000)` → `2026-02-02T02:40:00+00:00` — A recent epoch second

### `date.parse(value, format)`

Returns `string`. Parse using the same tokens as `format`; no offset → clock time zone.

- `date.parse("2026-03-14", "YYYY-MM-DD")` → `2026-03-14T00:00:00+00:00` — Parse a date-only string
- `date.parse("2026-03-14 10:00:00+0200", "YYYY-MM-DD HH:mm:ssZ")` → `2026-03-14T10:00:00+02:00` — An explicit offset in the input is preserved (offset token `Z`; literal letters like `T` are not allowed)
- `date.parse("2026-03-14 08:30", "YYYY-MM-DD HH:mm")` → `2026-03-14T08:30:00+00:00` — Parse date and time together

### `date.startOf(date, unit)`

Returns `string`. Truncate to the start of the current `unit` (weeks start Monday).

- `date.startOf("2026-03-14T10:30:00+00:00", "day")` → `2026-03-14T00:00:00+00:00` — Start of the current day
- `date.startOf("2026-03-14T10:30:00+00:00", "month")` → `2026-03-01T00:00:00+00:00` — Start of the current month
- `date.startOf("2026-03-14T10:30:00+00:00", "quarter")` → `2026-01-01T00:00:00+00:00` — Start of the current quarter
- `date.startOf("2026-03-14T10:30:00+00:00", "week")` → `2026-03-09T00:00:00+00:00` — Weeks start on Monday

### `date.timestamp(value)`

Returns `number`. Datetime → epoch seconds.

- `date.timestamp("1970-01-01T00:00:00+00:00")` → `0.0` — Epoch of the Unix origin
- `date.timestamp("2026-01-01T00:00:00+00:00")` → `1767225600.0` — A 2026 datetime

### `date.toTimezone(date, zone)`

Returns `string`. Convert to an IANA zone (e.g. `"Asia/Shanghai"`).

- `date.toTimezone("2026-01-01T00:00:00+00:00", "Asia/Shanghai")` → `2026-01-01T08:00:00+08:00` — Show UTC midnight in Beijing time
- `date.toTimezone("2026-01-01T00:00:00+00:00", "America/New_York")` → `2025-12-31T19:00:00-05:00` — Convert to US Eastern
- `date.toTimezone("2026-01-01T08:00:00+08:00", "UTC")` → `2026-01-01T00:00:00+00:00` — Convert back to UTC

## decimal

Banker's rounding (`ROUND_HALF_EVEN`), `places` must be 0–18. Prefer these over `Math.round` for money.


### `decimal.format(value, places)`

Returns `string`. Round to `places` and format as a fixed-point string — ideal for money.

- `decimal.format(2, 1)` → `"2.0"` — Always show one decimal place
- `decimal.format(19.5, 2)` → `"19.50"` — Format a total with exactly two places
- `decimal.format(1234.5, 0)` → `"1234"` — Large values keep the integer part
- `decimal.format(7.0, 0)` → `"7"` — Zero places trim the decimal point

### `decimal.round(value, places)`

Returns `number`. Round to `places` decimals.

- `decimal.round(2.5, 0)` → `2.0` — Ties go to the even neighbor: 2.5 → 2 (and 3.5 would be 4)
- `decimal.round(2.675, 2)` → `2.68` — Half-even on the third decimal
- `decimal.round(1.234, 2)` → `1.23` — A value below the half point rounds down
- `decimal.round(2.7, 0)` → `3.0` — Zero places returns a whole number

## html

Escape text for safe embedding in HTML output.


### `html.escape(value)`

Returns `string`. Escape `& < > " '` for safe embedding in HTML text and attributes.

- `html.escape("<script>")` → `"&lt;script&gt;"` — Defuse a script tag before rendering user content
- `html.escape("R&D & ops")` → `"R&amp;D &amp; ops"` — Escape ampersands in titles
- `html.escape("\"x\"")` → `"&quot;x&quot;"` — Quotes are escaped so attributes stay safe

## object

Inspect, reshape and merge objects. Paths are dot strings; numeric segments index into arrays.


### `object.get(object, path, default?)`

Returns `any`. Value at `path`, or `default` (default `null`) when absent.

- `object.get({"a": {"b": 1}}, "a.b")` → `1` — Read a nested field
- `object.get({"list": [10, 20]}, "list.1")` → `20` — Numeric segments index into arrays
- `object.get({"a": 1}, "x.y", "n/a")` → `"n/a"` — Missing path with a default feeds the branch a fallback
- `object.get({"a": 1}, "x.y")` → `null` — Missing path without a default yields null

### `object.has(object, path)`

Returns `boolean`. Whether `path` resolves.

- `object.has({"a": {"b": 0}}, "a.b")` → `true` — A present key is true even when its value is 0
- `object.has({"a": 1}, "b")` → `false` — Absent key is false
- `object.has({"a": 1}, "a")` → `true` — Top-level check

### `object.keys(value)`

Returns `array`. Keys as an array.

- `object.keys({"a": 1, "b": 2})` → `["a", "b"]` — Iterate dynamically over an unknown payload shape
- `object.keys({})` → `[]` — An empty object has no keys

### `object.mapFields(data, rules)`

Returns `object / array`. Field mapping for reshaping API payloads; accepts one object or an array. Rules: `{"dest": {"paths": ["a.b", "fallback"], "default": ..., "required": true, "convert": "integer"}}` — `paths` are tried in order, `required` and `default` are mutually exclusive, `convert` uses the `convert` family kinds (`string`, `integer`, `float`, `boolean`, `decimal`).

- `object.mapFields({"full_name": "Ada"}, {"name": "full_name"})` → `{"name": "Ada"}` — Rename a field
- `object.mapFields({"b": 2}, {"x": {"paths": ["a", "b"]}})` → `{"x": 2}` — Try source fields in order — the first present one wins
- `object.mapFields({"a": 1}, {"x": {"paths": ["zzz"], "default": 0}})` → `{"x": 0}` — Fall back to a default when nothing is present
- `object.mapFields({"count": "3"}, {"n": {"paths": ["count"], "convert": "integer"}})` → `{"n": 3}` — Convert on the way in: a numeric string becomes an integer
- `object.mapFields([{"id": 1}, {"id": 2}], {"id": "id"})` → `[{"id": 1}, {"id": 2}]` — Map a whole array of rows with one rule set

### `object.merge(object, other)`

Returns `object`. Shallow merge, `other` wins on conflicts.

- `object.merge({"a": 1, "keep": true}, {"a": 9})` → `{"a": 9, "keep": true}` — Overlay request defaults with caller overrides
- `object.merge({"a": 1}, {"b": 2})` → `{"a": 1, "b": 2}` — Disjoint objects concatenate
- `object.merge({"n": {"x": 1}}, {"n": {"y": 2}})` → `{"n": {"y": 2}}` — Merge is shallow — nested objects are replaced, not merged

### `object.omit(object, keys)`

Returns `object`. Copy without the listed keys.

- `object.omit({"token": "x", "data": 1}, ["token"])` → `{"data": 1}` — Strip secrets before forwarding a payload
- `object.omit({"a": 1}, ["zzz"])` → `{"a": 1}` — Removing a missing key changes nothing
- `object.omit({"a": 1, "b": 2, "c": 3}, ["a", "b"])` → `{"c": 3}` — Drop several keys at once

### `object.pick(object, keys)`

Returns `object`. Copy with only the listed keys (missing keys are skipped).

- `object.pick({"a": 1, "b": 2}, ["a"])` → `{"a": 1}` — Whitelist fields before logging
- `object.pick({"a": 1}, ["a", "z"])` → `{"a": 1}` — Missing keys are silently skipped
- `object.pick({"a": 1}, [])` → `{}` — An empty allowlist yields an empty object

### `object.values(value)`

Returns `array`. Values as an array.

- `object.values({"a": 1, "b": 2})` → `[1, 2]` — Collect values for array functions
- `object.values({})` → `[]` — An empty object yields an empty array

## regex

Uses the `regex` module (Unicode-aware). Pattern ≤ 512 bytes, subject ≤ 64 KiB, 50 ms match budget, ≤ 1,000 matches per call; invalid patterns raise `EXPRESSION_VALUE_INVALID`, deadline overruns raise `EXPRESSION_LIMIT_EXCEEDED`. Replacements are **literal text** — no backreferences.


### `regex.extract(text, pattern, group?)`

Returns `string`. First match, or capture group `group` (0 = whole match); `null` when there is no match.

- `regex.extract("order A-1024 paid", "A-\\d+")` → `"A-1024"` — Pull an order code out of free text
- `regex.extract("a1b2", "(\\w)(\\d)", 2)` → `"1"` — Capture group 2 of the first match
- `regex.extract("abc", "\\d+")` → `null` — No match yields null so the branch can handle it
- `regex.extract("user@example.com", "@(.+)$", 1)` → `"example.com"` — Extract the domain of an email-like string

### `regex.matchAll(text, pattern)`

Returns `array`. All matches as an array of strings.

- `regex.matchAll("a1b22", "\\d+")` → `["1", "22"]` — Collect every number in a string
- `regex.matchAll("no digits", "\\d+")` → `[]` — No matches yields an empty array
- `regex.matchAll("plan 2026 and 2027", "\\d{4}")` → `["2026", "2027"]` — Grab all year-like tokens

### `regex.replace(text, pattern, replacement)`

Returns `string`. Replace every match with the literal `replacement`.

- `regex.replace("a-b-c", "-", "+")` → `"a+b+c"` — Normalize separators everywhere
- `regex.replace("pass w0rd", "\\d", "*")` → `"pass w*rd"` — Mask every digit before logging
- `regex.replace("abc", "x", "y")` → `"abc"` — Patterns with no matches leave the text unchanged

### `regex.test(text, pattern)`

Returns `boolean`. Whether the pattern matches anywhere.

- `regex.test("user@example.com", "^[^@]+@[^@]+$")` → `true` — Validate an email shape before routing
- `regex.test("nope", "^\\d+$")` → `false` — Reject non-numeric input
- `regex.test("ABC123", "[a-z]+\\d")` → `false` — Case matters

## string

`slice` / `indexOf` count **UTF-16 code units** (JavaScript semantics), so emoji and other astral characters count as two.


### `string.concat(text, ...parts)`

Returns `string`. Concatenate.

- `string.concat("Hello", " ", "world")` → `"Hello world"` — Build a greeting from parts
- `string.concat("a")` → `"a"` — Single argument passes through
- `string.concat("ORD-", "1", "-", "24")` → `"ORD-1-24"` — Assemble an order reference

### `string.endsWith(value, search)`

Returns `boolean`. Suffix check.

- `string.endsWith("report.pdf", ".pdf")` → `true` — Route PDFs differently from other uploads
- `string.endsWith("report.pdf", ".csv")` → `false` — Wrong extension is false
- `string.endsWith("abc", "")` → `true` — Empty suffix always matches

### `string.includes(value, search)`

Returns `boolean`. Substring check.

- `string.includes("Hello world", "world")` → `true` — Keyword gate before a branch
- `string.includes("hello", "Hello")` → `false` — Case-sensitive
- `string.includes("a1b", "1")` → `true` — Single characters work

### `string.indexOf(value, search)`

Returns `integer`. First index (UTF-16 units), `-1` when absent.

- `string.indexOf("hello world", "world")` → `6` — Locate a delimiter for manual splitting
- `string.indexOf("banana", "na")` → `2` — First occurrence wins
- `string.indexOf("abc", "z")` → `-1` — Absent is -1, not an error

### `string.padEnd(text, length, padding?)`

Returns `string`. Pad to `length` (≤ 1,048,576) with `padding` (default `" "`) on the right; no-op when already long enough.

- `string.padEnd("7", 3, "0")` → `"700"` — Zero-pad to the right for fixed-width output
- `string.padEnd("7", 3)` → `"7  "` — Default padding is a space
- `string.padEnd("12345", 3, "0")` → `"12345"` — Already long enough — unchanged

### `string.padStart(text, length, padding?)`

Returns `string`. Same, padded on the left.

- `string.padStart("7", 3, "0")` → `"007"` — Zero-pad a numeric id to fixed width
- `string.padStart("42", 5, ".")` → `"...42"` — Dot-pad for alignment
- `string.padStart("12345", 3, "0")` → `"12345"` — Already long enough — unchanged

### `string.replace(text, search, replacement)`

Returns `string`. Replace the **first** occurrence.

- `string.replace("2026/03/14", "/", "-")` → `"2026-03/14"` — Only the first occurrence changes
- `string.replace("aaa", "a", "b")` → `"baa"` — Replace the first of several repeats
- `string.replace("abc", "x", "y")` → `"abc"` — Absent search leaves the text unchanged

### `string.replaceAll(text, search, replacement)`

Returns `string`. Replace every occurrence.

- `string.replaceAll("2026/03/14", "/", "-")` → `"2026-03-14"` — Normalize every separator
- `string.replaceAll("a-b-c", "-", "")` → `"abc"` — Delete every occurrence with an empty replacement
- `string.replaceAll("aaa", "aa", "b")` → `"ba"` — Non-overlapping matches only

### `string.slice(value, start?, end?)`

Returns `string`. Substring by UTF-16 units, `end` exclusive.

- `string.slice("Hello world", 6)` → `"world"` — Everything after index 6
- `string.slice("Hello", 1, 4)` → `"ell"` — A middle window
- `string.slice("Hello", -5)` → `"Hello"` — Negative start counts from the end
- `string.slice("你好世界", 1, 3)` → `"好世"` — CJK text slices per character

### `string.split(text, separator)`

Returns `array`. Split on a non-empty literal separator.

- `string.split("a,b,c", ",")` → `["a", "b", "c"]` — Break a CSV line into fields
- `string.split("2026-03-14", "-")` → `["2026", "03", "14"]` — Split an ISO date into parts
- `string.split("a//b", "/")` → `["a", "", "b"]` — Empty fields are preserved

### `string.startsWith(value, search)`

Returns `boolean`. Prefix check.

- `string.startsWith("/api/v1", "/api")` → `true` — Route only API paths
- `string.startsWith("v2", "/api")` → `false` — Non-matching prefix is false
- `string.startsWith("Hello", "H")` → `true` — Single-character prefix

### `string.toLowerCase(value)`

Returns `string`. Lowercase.

- `string.toLowerCase("Hello WORLD")` → `"hello world"` — Normalize case before comparison
- `string.toLowerCase("abc")` → `"abc"` — Already lowercase — unchanged

### `string.toUpperCase(value)`

Returns `string`. Uppercase.

- `string.toUpperCase("abc-123")` → `"ABC-123"` — Normalize codes for matching
- `string.toUpperCase("ABC")` → `"ABC"` — Already uppercase — unchanged

### `string.trim(value)`

Returns `string`. Trim both ends.

- `string.trim("  hi  ")` → `"hi"` — Clean up form input
- `string.trim("\ttext\n")` → `"text"` — Tabs and newlines count as whitespace
- `string.trim("x")` → `"x"` — Nothing to trim — unchanged

### `string.trimEnd(value)`

Returns `string`. Trim the right end.

- `string.trimEnd("hi  ")` → `"hi"` — Drop trailing spaces
- `string.trimEnd("  hi  ")` → `"  hi"` — Left side untouched

### `string.trimStart(value)`

Returns `string`. Trim the left end.

- `string.trimStart("  hi")` → `"hi"` — Drop leading spaces
- `string.trimStart("  hi  ")` → `"hi  "` — Right side untouched

## url

Percent-encoding, query strings and URL splitting.


### `url.buildQuery(value)`

Returns `string`. Build a query string from an array of `[key, value]` pairs.

- `url.buildQuery([["page", "2"], ["q", "a b"]])` → `"page=2&q=a+b"` — Build a paginated search query
- `url.buildQuery([["flag", "1"]])` → `"flag=1"` — Single pair
- `url.buildQuery([["label", "café"]])` → `"label=caf%C3%A9"` — Values are percent-encoded on the way in

### `url.decode(value)`

Returns `string`. Percent-decode (strict; invalid escapes are an error).

- `url.decode("a%20b")` → `"a b"` — Decode a space from a query value
- `url.decode("%E4%BD%A0%E5%A5%BD")` → `"你好"` — Decode UTF-8 bytes into text
- `url.decode("plain")` → `"plain"` — Plain text passes through

### `url.encode(value)`

Returns `string`. Percent-encode with no safe characters (all reserved characters escaped).

- `url.encode("a b&c")` → `"a%20b%26c"` — Escape a value that contains query syntax
- `url.encode("你好")` → `"%E4%BD%A0%E5%A5%BD"` — Non-ASCII encodes as UTF-8 percent escapes
- `url.encode("a.b")` → `"a.b"` — Unreserved characters like dots survive

### `url.parse(value)`

Returns `object`. Split into `{"scheme", "netloc", "path", "query", "fragment"}`.

- `url.parse("https://example.com:8443/api?x=1#top")` → `{"scheme": "https", "netloc": "example.com:8443", "path": "/api", "query": "x=1", "fragment": "top"}` — Split a full URL into its parts
- `url.parse("mailto:a@b.c")` → `{"scheme": "mailto", "netloc": "", "path": "a@b.c", "query": "", "fragment": ""}` — URLs without host or query yield empty fields
- `url.parse("/api/v1/tasks")` → `{"scheme": "", "netloc": "", "path": "/api/v1/tasks", "query": "", "fragment": ""}` — A bare path

### `url.parseQuery(value)`

Returns `array`. Query string → array of `[key, value]` pairs, blank values kept.

- `url.parseQuery("a=1&b=2")` → `[["a", "1"], ["b", "2"]]` — Parse two parameters
- `url.parseQuery("a=&b=2")` → `[["a", ""], ["b", "2"]]` — Blank values are kept
- `url.parseQuery("x=%E4%BD%A0")` → `[["x", "你"]]` — Values are decoded

## value

Null/empty/missing checks and loose typing helpers — the guard rails for condition nodes.


### `value.coalesce(value, ...values)`

Returns `any`. First non-null, non-missing argument.

- `value.coalesce(null, 2, 3)` → `2` — Prefer a caller-supplied value, fall back to a default
- `value.coalesce(null, null, 5)` → `5` — All-null chains fall through to the last candidate
- `value.coalesce("a", "b")` → `"a"` — A real value short-circuits

### `value.isBlank(value)`

Returns `boolean`. String consisting only of whitespace.

- `value.isBlank("  ")` → `true` — Whitespace-only counts as blank
- `value.isBlank("")` → `true` — The empty string is blank
- `value.isBlank("a")` → `false` — Real content is not blank
- `value.isBlank(null)` → `false` — Non-strings (like null) are not blank

### `value.isEmpty(value)`

Returns `boolean`. Empty string, array or object.

- `value.isEmpty("")` → `true` — Empty string
- `value.isEmpty([])` → `true` — Empty array — e.g. no search results
- `value.isEmpty({})` → `true` — Empty object
- `value.isEmpty([1])` → `false` — Non-empty array is false

### `value.isMissing(value)`

Returns `boolean`. Value is absent (e.g. after an optional-chain miss).

- `value.isMissing(input.meta?.traceId)  # input {"meta": {}} → true` → `true` — `input.meta?.traceId` when meta has no traceId — optional chains yield missing
- `value.isMissing(input.meta?.traceId)  # input {"meta": {"traceId": "t1"}} → false` → `false` — The same expression when traceId exists
- `value.isMissing("x")` → `false` — Real values are never missing
- `value.isMissing(null)` → `false` — Null is not missing — use value.isNull for that

### `value.isNull(value)`

Returns `boolean`. Value is exactly `null`.

- `value.isNull(null)` → `true` — Null itself
- `value.isNull(0)` → `false` — Zero is not null
- `value.isNull("")` → `false` — The empty string is not null

### `value.typeOf(value)`

Returns `string`. One of `string`, `number`, `boolean`, `object`, `array`, `null`, `decimal`.

- `value.typeOf(1)` → `"number"` — Integers and floats are both number
- `value.typeOf(1.5)` → `"number"` — Floats are number too
- `value.typeOf({"a": 1})` → `"object"` — Distinguish arrays from objects before looping
- `value.typeOf(null)` → `"null"` — Null has its own type
- `value.typeOf(true)` → `"boolean"` — Booleans are boolean
## Error codes

| Code | Meaning |
| --- | --- |
| `FUNCTION_ARGUMENT_INVALID` | Argument count or structure does not match the signature |
| `EXPRESSION_TYPE_ERROR` | Argument of the wrong type (e.g. `Math.abs("x")`) |
| `EXPRESSION_VALUE_INVALID` | Value rejected semantically (invalid regex, invalid base64, non-integral integer conversion) |
| `EXPRESSION_LIMIT_EXCEEDED` | Size/time/iteration limit hit |
| `FIELD_MAPPING_INVALID` | Malformed `object.mapFields` rule (details include the row index and destination) |

All fail the node (or the condition evaluation) at run time — validate expressions up front with the [preview endpoint](functions_expressions.md#7-preview-before-you-publish).

## Verify against your instance

The catalog is served live and is the source of truth for signatures, examples and versions:

```bash
curl -s "http://127.0.0.1:8000/api/v1/functions?page_size=100" \
  -H "Authorization: Bearer $ENGINE_ADMIN_TOKEN" | python3 -m json.tool
```
