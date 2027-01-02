/* dc1 Function reference data.
 * Descriptors (signature, parameters, return, errors, starter example) come live from
 * GET /api/v1/functions. This file adds the built-in id list (also used by Task Builder
 * expression checks), family metadata, plain-language summaries and practical examples. */
'use strict';

const FUNCTION_DOC_FAMILIES = [
  { id: 'string', title: 'String', blurb: 'Inspect, slice and rewrite text. String values also accept receiver calls such as value.trim().' },
  { id: 'array', title: 'Array', blurb: 'Work with lists: join, slice, sort, group and aggregate. Lists also accept receiver calls such as list.join(",").' },
  { id: 'date', title: 'Date', blurb: 'Create, format, parse and shift instants in the expression timezone. Date values accept receiver calls such as now().format("YYYY").' },
  { id: 'object', title: 'Object', blurb: 'Read paths, reshape fields and copy objects.' },
  { id: 'value', title: 'Value', blurb: 'Type checks and null / missing helpers.' },
  { id: 'Math', title: 'Math', blurb: 'Numeric helpers for finite numbers.' },
  { id: 'convert', title: 'Convert', blurb: 'Explicit conversions between primitive types.' },
  { id: 'JSON', title: 'JSON', blurb: 'Parse and serialise JSON strings.' },
  { id: 'decimal', title: 'Decimal', blurb: 'Half-even rounding and fixed-point formatting without binary float noise.' },
  { id: 'regex', title: 'Regex', blurb: 'Regular-expression matching with a per-call time limit.' },
  { id: 'base64', title: 'Base64', blurb: 'Encode and decode UTF-8 text as Base64.' },
  { id: 'url', title: 'URL', blurb: 'Percent-encoding, URL parts and query strings.' },
  { id: 'html', title: 'HTML', blurb: 'Escape text for safe HTML output.' }
];

const FUNCTION_DOC_GROUPS = [
  {
    family: 'string',
    entries: [
      { id: 'string.trim', summary: 'Remove leading and trailing whitespace.', example: 'string.trim(input.name)', receiver: 'input.name.trim()' },
      { id: 'string.trimStart', summary: 'Remove leading whitespace only.', example: 'string.trimStart(input.message)', receiver: 'input.message.trimStart()' },
      { id: 'string.trimEnd', summary: 'Remove trailing whitespace only.', example: 'string.trimEnd(input.message)', receiver: 'input.message.trimEnd()' },
      { id: 'string.toUpperCase', summary: 'Convert text to upper case.', example: 'string.toUpperCase(input.code)', receiver: 'input.code.toUpperCase()' },
      { id: 'string.toLowerCase', summary: 'Convert text to lower case.', example: 'string.toLowerCase(input.email)', receiver: 'input.email.toLowerCase()' },
      { id: 'string.includes', summary: 'True when text contains search (case-sensitive).', example: "string.includes(input.subject, 'invoice')", receiver: "input.subject.includes('invoice')" },
      { id: 'string.startsWith', summary: 'True when text starts with search.', example: "string.startsWith(input.path, '/api/')" },
      { id: 'string.endsWith', summary: 'True when text ends with search.', example: "string.endsWith(input.file, '.csv')" },
      { id: 'string.indexOf', summary: 'Zero-based UTF-16 index of the first occurrence, or -1 when absent.', example: "string.indexOf(input.text, '@')" },
      { id: 'string.slice', summary: 'Extract a substring by UTF-16 offsets. Negative offsets count from the end; end is optional.', example: 'string.slice(input.code, 0, 4)', params: { start: 'Start offset; negative counts from the end.', end: 'End offset (exclusive); optional.' } },
      { id: 'string.replace', summary: 'Replace the first occurrence of search. Search must be non-empty; replacement is literal text.', example: "string.replace(input.phone, '-', '')" },
      { id: 'string.replaceAll', summary: 'Replace every non-overlapping occurrence of search with literal replacement text.', example: "string.replaceAll(input.csvLine, ';', ',')" },
      { id: 'string.split', summary: 'Split text on a non-empty separator into an array (at most 10000 parts).', example: "string.split(input.tags, ',')" },
      { id: 'string.concat', summary: 'Concatenate the text with one or more additional strings.', example: "string.concat(input.first, ' ', input.last)" },
      { id: 'string.padStart', summary: 'Left-pad to length with padding (default a single space). Longer text is returned unchanged.', example: "string.padStart(input.code, 6, '0')", params: { length: 'Target minimum length.', padding: 'Pad text; default " ". Can be several characters.' } },
      { id: 'string.padEnd', summary: 'Right-pad to length with padding (default a single space).', example: "string.padEnd(input.code, 6, '0')" }
    ]
  },
  {
    family: 'array',
    entries: [
      { id: 'array.first', summary: 'First element, or null when the array is empty.', example: 'array.first(nodes.q.output.rows)', receiver: 'nodes.q.output.rows.first()' },
      { id: 'array.last', summary: 'Last element, or null when the array is empty.', example: 'array.last(input.items)' },
      { id: 'array.slice', summary: 'Sub-array between start and end; negative offsets count from the end.', example: 'array.slice(input.items, 0, 10)' },
      { id: 'array.concat', summary: 'New array with the second array appended.', example: 'array.concat(input.a, input.b)' },
      { id: 'array.flat', summary: 'Flatten one level of nested arrays.', example: 'array.flat(input.groups)' },
      { id: 'array.includes', summary: 'True when an element equals search with the same type (no 1 vs "1" coercion).', example: "array.includes(input.roles, 'admin')" },
      { id: 'array.join', summary: 'Join an array of strings with a separator.', example: "array.join(input.tags, ', ')", receiver: "input.tags.join(', ')" },
      { id: 'array.unique', summary: 'Keep the first occurrence of each distinct value (type-sensitive).', example: 'array.unique(input.tags)' },
      { id: 'array.distinctBy', summary: 'Keep the first item for each distinct value found at path.', example: "array.distinctBy(nodes.q.output.rows, 'sku')", params: { path: 'Dot path inside each item; numeric segments index arrays.' } },
      { id: 'array.pluck', summary: 'Values found at path for every item; fails if any item lacks the path.', example: "array.pluck(nodes.q.output.rows, 'sku')", params: { path: 'Dot path inside each item.' } },
      { id: 'array.sortBy', summary: 'Sort items by the value at path (all numbers or all strings). Stable.', example: "array.sortBy(nodes.q.output.rows, 'created_at', 'desc')", params: { path: 'Dot path inside each item.', direction: 'asc (default) or desc.' } },
      { id: 'array.groupBy', summary: 'Group items into an object keyed by the string value at path.', example: "array.groupBy(nodes.q.output.rows, 'status')", tips: ['Only string keys are allowed; numeric keys fail with EXPRESSION_TYPE_ERROR.'] },
      { id: 'array.chunk', summary: 'Split into consecutive sub-arrays of size.', example: 'array.chunk(input.items, 100)', params: { size: 'Positive integer chunk size.' } },
      { id: 'array.range', summary: 'Array of integers from start up to stop (exclusive) with step (default 1), at most 10000 items.', example: 'array.range(0, 5)', params: { start: 'First integer.', stop: 'Exclusive upper bound.', step: 'Optional step; negative counts down.' } },
      { id: 'array.sum', summary: 'Sum of all numbers; 0 for an empty array.', example: 'array.sum(array.pluck(input.lines, "amount"))' },
      { id: 'array.avg', summary: 'Arithmetic mean of numbers; null for an empty array.', example: 'array.avg(input.scores)' },
      { id: 'array.min', summary: 'Smallest number; null for an empty array.', example: 'array.min(input.scores)' },
      { id: 'array.max', summary: 'Largest number; null for an empty array.', example: 'array.max(input.scores)' }
    ]
  },
  {
    family: 'date',
    entries: [
      { id: 'date.now', summary: 'Current instant from the Task expression clock. `now()` is shorthand for `date.now()`.', example: "now()", tips: ['The clock is `settings.expression_clock`: `run_start` (default), `node_start`, or `scheduled` for schedule-only Tasks.'] },
      { id: 'date.parse', summary: 'Parse text with a date format in the expression timezone and return an ISO date-time.', example: "date.parse(input.day, 'YYYY-MM-DD')", params: { value: 'Text to parse.', format: 'Token format: YYYY MM DD HH mm ss SSS Z.' }, tips: ['Text without an offset is interpreted in the expression timezone. Ambiguous local times around DST changes are rejected.'] },
      { id: 'date.format', summary: 'Format an instant with date tokens.', example: "now().format('YYYY-MM-DD HH:mm')", params: { value: 'Instant (ISO date-time).', format: 'Tokens: YYYY MM DD HH mm ss SSS Z. %-style patterns are rejected.' }, tips: ['`Z` formats the numeric offset, for example +08:00.'] },
      { id: 'date.add', summary: 'Add an integer number of units to an instant. Calendar units keep local wall time; hour/minute/second add absolute time.', example: "now().add(-1, 'day').format('YYYY-MM-DD')", params: { amount: 'Integer amount; may be negative.', unit: 'year, quarter, month, week, day, hour, minute or second.' } },
      { id: 'date.diff', summary: 'Whole units between two instants: date minus other.', example: "date.diff(input.finishedAt, input.startedAt, 'hour')", params: { other: 'Instant to subtract.', unit: 'hour, minute or second.' } },
      { id: 'date.startOf', summary: 'Move back to the start of the unit in the expression timezone.', example: "now().startOf('month').format('YYYY-MM-DD')", params: { unit: 'year, quarter, month, week (starts Monday), day, hour, minute or second.' } },
      { id: 'date.endOf', summary: 'Move to the last instant of the unit (for example day → 23:59:59.999).', example: "now().endOf('day').format('YYYY-MM-DD HH:mm:ss.SSS')" },
      { id: 'date.toTimezone', summary: 'Convert an instant to another IANA timezone.', example: "now().toTimezone('UTC').format('YYYY-MM-DD HH:mm')", params: { zone: 'IANA zone name such as Asia/Shanghai or UTC.' } },
      { id: 'date.timestamp', summary: 'Unix timestamp in seconds as a number.', example: 'date.timestamp(date.now())' },
      { id: 'date.fromTimestamp', summary: 'Convert Unix seconds to an ISO date-time in the expression timezone.', example: 'date.fromTimestamp(input.epoch)' }
    ]
  },
  {
    family: 'object',
    entries: [
      { id: 'object.get', summary: 'Read a dot-path from an object or array (numeric segments index arrays). Returns default when the path is missing.', example: "object.get(input.user, 'profile.email', 'n/a')", params: { object: 'Object or array to read.', path: 'Dot path, for example profile.email or rows.0.id.', default: 'Value returned when the path is missing; default null.' } },
      { id: 'object.has', summary: 'True when the dot-path resolves to a value, even when that value is null.', example: "object.has(input.user, 'profile.email')" },
      { id: 'object.keys', summary: 'Array of the object owns keys, in insertion order.', example: 'object.keys(input.payload)' },
      { id: 'object.values', summary: 'Array of the object owns values, in insertion order.', example: 'object.values(input.payload)' },
      { id: 'object.merge', summary: 'Shallow merge; keys in other override the first object.', example: 'object.merge(input.defaults, input.overrides)' },
      { id: 'object.pick', summary: 'Shallow copy containing only the listed keys that exist.', example: "object.pick(input.user, ['id', 'name'])" },
      { id: 'object.omit', summary: 'Shallow copy without the listed keys.', example: "object.omit(input.user, ['password', 'token'])" },
      { id: 'object.mapFields', summary: 'Reshape one object, or each object of an array, with mapping rules.', example: 'object.mapFields(input, {"user_name": "user.name", "age": {"paths": ["age"], "default": 0, "convert": "integer"}})', params: { rules: 'Object of destination → source path string, or {paths:[...], default?, required?, convert?}. convert accepts string, boolean, integer, float or decimal.' }, tips: ['When data is an array the result is an array of mapped objects. Invalid rules fail with FIELD_MAPPING_INVALID.'] }
    ]
  },
  {
    family: 'value',
    entries: [
      { id: 'value.coalesce', summary: 'Return the first argument that is neither null nor missing.', example: "value.coalesce(input.nickname, input.name, 'anonymous')" },
      { id: 'value.isMissing', summary: 'True when an optional lookup did not resolve at all (distinct from null).', example: 'value.isMissing(input.optional?.field)' },
      { id: 'value.isNull', summary: 'True only when the value is null.', example: 'value.isNull(input.deleted_at)' },
      { id: 'value.isEmpty', summary: 'True for an empty string, empty array or empty object; false for null and other types.', example: 'value.isEmpty(input.tags)' },
      { id: 'value.isBlank', summary: 'True when the value is a string containing only whitespace.', example: 'value.isBlank(input.note)' },
      { id: 'value.typeOf', summary: 'Type name: string, number, decimal, boolean, null, array or object.', example: 'value.typeOf(input.amount)' }
    ]
  },
  {
    family: 'Math',
    entries: [
      { id: 'Math.abs', summary: 'Absolute value of a number.', example: 'Math.abs(input.delta)' },
      { id: 'Math.round', summary: 'Nearest integer; halves round up (2.5 → 3).', example: 'Math.round(input.ratio)' },
      { id: 'Math.ceil', summary: 'Smallest integer greater than or equal to the value.', example: 'Math.ceil(input.count / 10)' },
      { id: 'Math.floor', summary: 'Largest integer less than or equal to the value.', example: 'Math.floor(input.count / 10)' },
      { id: 'Math.max', summary: 'Largest of one or more numbers.', example: 'Math.max(0, input.amount)' },
      { id: 'Math.min', summary: 'Smallest of one or more numbers.', example: 'Math.min(input.amount, 1000)' }
    ]
  },
  {
    family: 'convert',
    entries: [
      { id: 'convert.toString', summary: 'Convert a boolean or number to text (true → "true", numbers without quotes).', example: "convert.toString(input.id)" },
      { id: 'convert.toInteger', summary: 'Convert a number or numeric text to an integer; fractional values and booleans are rejected.', example: "convert.toInteger(input.qty)" },
      { id: 'convert.toFloat', summary: 'Convert a number or numeric text to a finite float.', example: "convert.toFloat(input.price)" },
      { id: 'convert.toDecimal', summary: 'Convert a number or numeric text to an exact decimal string.', example: "convert.toDecimal(input.price)" },
      { id: 'convert.toBoolean', summary: 'Accept a boolean or the strings "true" / "false".', example: "convert.toBoolean(input.flag)" },
      { id: 'convert.toDate', summary: 'Alias of date.parse(value, format): parse text into an ISO date-time.', example: "convert.toDate(input.day, 'YYYY-MM-DD')" }
    ]
  },
  {
    family: 'JSON',
    entries: [
      { id: 'JSON.parse', summary: 'Parse a JSON string. Duplicate object keys are rejected.', example: 'JSON.parse(input.raw)' },
      { id: 'JSON.stringify', summary: 'Serialise a value to compact JSON, keeping non-ASCII characters as text.', example: 'JSON.stringify(input.payload)' }
    ]
  },
  {
    family: 'decimal',
    entries: [
      { id: 'decimal.round', summary: 'Round half-even to places (0–18) and return a JSON number.', example: 'decimal.round(input.amount, 2)', params: { places: 'Decimal places 0–18.' } },
      { id: 'decimal.format', summary: 'Round half-even to places and return a fixed-point string with trailing zeros.', example: 'decimal.format(input.amount, 2)' }
    ]
  },
  {
    family: 'regex',
    entries: [
      { id: 'regex.test', summary: 'True when the pattern matches anywhere in text.', example: "regex.test(input.email, '^[^@]+@[^@]+\\\\.[a-z]{2,}$')", params: { pattern: 'Regular expression (Python regex syntax).' }, tips: ['Each call has a 50 ms match deadline; patterns up to 512 bytes and text up to 64 KiB.'] },
      { id: 'regex.extract', summary: 'Return capture group N of the first match (default 0 = whole match), or null when there is no match.', example: "regex.extract(input.url, 'orders/(\\\\d+)', 1)", params: { group: 'Capture group index; default 0 is the whole match.' } },
      { id: 'regex.matchAll', summary: 'Array of all non-overlapping full matches (at most 1000).', example: "regex.matchAll(input.text, '[A-Z]{2}\\\\d{4}')" },
      { id: 'regex.replace', summary: 'Replace every match with literal replacement text (no back-reference expansion).', example: "regex.replace(input.text, '\\\\s+', '-')" }
    ]
  },
  {
    family: 'base64',
    entries: [
      { id: 'base64.encode', summary: 'Encode UTF-8 text as standard Base64.', example: 'base64.encode(input.text)' },
      { id: 'base64.decode', summary: 'Decode Base64 into UTF-8 text; invalid input fails with EXPRESSION_VALUE_INVALID.', example: 'base64.decode(input.token)' }
    ]
  },
  {
    family: 'url',
    entries: [
      { id: 'url.encode', summary: 'Percent-encode all characters except A–Z a–z 0–9 _ . - ~.', example: 'url.encode(input.search)' },
      { id: 'url.decode', summary: 'Percent-decode a URL component into text.', example: 'url.decode(input.encoded)' },
      { id: 'url.parse', summary: 'Split a URL into scheme, netloc, path, query and fragment strings.', example: "url.parse(input.link).path" },
      { id: 'url.parseQuery', summary: 'Parse a query string into an array of [key, value] string pairs, keeping blanks and duplicates.', example: "url.parseQuery(input.query)" },
      { id: 'url.buildQuery', summary: 'Encode an array of [key, value] pairs as a query string.', example: "url.buildQuery([['q', input.term], ['page', 2]])" }
    ]
  },
  {
    family: 'html',
    entries: [
      { id: 'html.escape', summary: 'Escape &, <, >, double quote and single quote for safe HTML text.', example: 'html.escape(input.title)' }
    ]
  }
];

const FUNCTION_DOCS = {};
for (const group of FUNCTION_DOC_GROUPS) {
  for (const entry of group.entries) {
    FUNCTION_DOCS[entry.id] = { ...entry, family: group.family };
  }
}
const FUNCTION_DOC_IDS = Object.keys(FUNCTION_DOCS);
const FUNCTION_DOC_FAMILY_IDS = FUNCTION_DOC_FAMILIES.map(f => f.id);

function functionDocAnchor(id) {
  return 'doc-fn-' + String(id || '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '');
}

function functionDocFamily(familyId) {
  return FUNCTION_DOC_FAMILIES.find(f => f.id === familyId) || null;
}

function functionDocFamilyTitle(familyId) {
  const f = functionDocFamily(familyId);
  return f ? f.title : familyId;
}

function functionDocNote(id) {
  return FUNCTION_DOCS[id] || null;
}

function functionDocIsBuiltin(id) {
  return Object.hasOwn(FUNCTION_DOCS, id);
}
