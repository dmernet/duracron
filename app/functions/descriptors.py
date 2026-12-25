"""dc1 discovery metadata. Date examples use the Unix epoch in UTC."""

from .builtin import NAMES, SIGNATURES

DATE = "1970-01-01T00:00:00+00:00"
ANY = {}
NUM = {"type": "number"}
INT = {"type": "integer"}
STR = {"type": "string"}
BOOL = {"type": "boolean"}
OBJ = {"type": "object"}
ARR = {"type": "array"}
DT = {"type": "string", "format": "date-time"}
DEFAULT = {
    "default": None,
    "start": 0,
    "end": None,
    "padding": " ",
    "direction": "asc",
    "step": 1,
    "group": 0,
}
BUILTINS = {}


def add(names, types, result_type, args, result):
    for name in names.split():
        params = []
        for label, schema in zip(SIGNATURES[name], types, strict=True):
            key = label.rstrip("?").removeprefix("...")
            p = {"name": key, "schema": schema}
            if label.endswith("?"):
                p["default"] = DEFAULT[key]
            elif label.startswith("..."):
                p.update(
                    variadic=True, default=[], schema={"type": "array", "items": schema}
                )
            params.append(p)
        errors = ["FUNCTION_ARGUMENT_INVALID", "EXPRESSION_LIMIT_EXCEEDED"]
        if not name.startswith("value."):
            errors.extend(["EXPRESSION_TYPE_ERROR", "EXPRESSION_VALUE_INVALID"])
        if name == "object.mapFields":
            errors.append("FIELD_MAPPING_INVALID")
        BUILTINS[name] = {
            "parameters": params,
            "return_schema": result_type,
            "errors": errors,
            "examples": [{"args": args, "result": result}],
        }


add("Math.abs", [NUM], NUM, [-2], 2)
add("Math.ceil Math.floor Math.round", [NUM], INT, [2], 2)
add("Math.min Math.max", [NUM, NUM], NUM, [2], 2)
add("value.coalesce", [ANY, ANY], ANY, [None, 2], 2)
add("value.isMissing value.isNull value.isEmpty value.isBlank", [ANY], BOOL, [1], False)
add("value.typeOf", [ANY], STR, [1], "number")
add("JSON.parse", [STR], ANY, ["1"], 1)
add("JSON.stringify", [ANY], STR, [1], "1")
add(
    "decimal.round",
    [{"type": ["number", "string"]}, {"type": "integer", "minimum": 0, "maximum": 18}],
    NUM,
    [2, 1],
    2.0,
)
add(
    "decimal.format",
    [{"type": ["number", "string"]}, {"type": "integer", "minimum": 0, "maximum": 18}],
    STR,
    [2, 1],
    "2.0",
)
for op, schema, value in [
    ("String", STR, "2"),
    ("Float", NUM, 2.0),
    ("Integer", INT, 2),
    ("Decimal", {"type": "string", "format": "decimal"}, "2"),
]:
    add(
        "convert.to" + op,
        [{"type": ["number", "string"] + (["boolean"] if op == "String" else [])}],
        schema,
        ["2"],
        value,
    )
add("convert.toBoolean", [{"type": ["boolean", "string"]}], BOOL, ["true"], True)
add("date.now", [], DT, [], DATE)
add("date.parse convert.toDate", [STR, STR], DT, ["1970", "YYYY"], DATE)
add("date.format", [DT, STR], STR, [DATE, "YYYY"], "1970")
add("date.timestamp", [DT], NUM, [DATE], 0)
add("date.fromTimestamp", [NUM], DT, [0], DATE)
add("date.add", [DT, INT, STR], DT, [DATE, 0, "day"], DATE)
add("date.diff", [DT, DT, STR], INT, [DATE, DATE, "hour"], 0)
add("date.startOf", [DT, STR], DT, [DATE, "day"], DATE)
add("date.endOf", [DT, STR], DT, [DATE, "day"], "1970-01-01T23:59:59.999000+00:00")
add("date.toTimezone", [DT, STR], DT, [DATE, "UTC"], DATE)
container = {"type": ["object", "array"]}
add("object.mapFields", [container, OBJ], container, [{"x": 1}, {"y": "x"}], {"y": 1})
add("object.get", [container, STR, ANY], ANY, [{"x": 1}, "x"], 1)
add("object.has", [container, STR], BOOL, [{"x": 1}, "x"], True)
add("object.keys object.values", [OBJ], ARR, [{}], [])
add("object.merge", [OBJ, OBJ], OBJ, [{}, {}], {})
add(
    "object.pick object.omit", [OBJ, {"type": "array", "items": STR}], OBJ, [{}, []], {}
)
add(
    "string.trim string.trimStart string.trimEnd string.toUpperCase string.toLowerCase html.escape url.encode url.decode",
    [STR],
    STR,
    ["1"],
    "1",
)
add("base64.encode", [STR], STR, ["a"], "YQ==")
add("base64.decode", [STR], STR, ["YQ=="], "a")
add(
    "url.parse",
    [STR],
    OBJ,
    ["/a"],
    {"scheme": "", "netloc": "", "path": "/a", "query": "", "fragment": ""},
)
add("url.parseQuery", [STR], ARR, ["a=b"], [["a", "b"]])
add("url.buildQuery", [{"type": "array", "items": ARR}], STR, [[["a", "b"]]], "a=b")
add(
    "string.includes string.startsWith string.endsWith regex.test",
    [STR, STR],
    BOOL,
    ["a", "a"],
    True,
)
add("string.indexOf", [STR, STR], INT, ["a", "a"], 0)
add("string.concat", [STR, STR], STR, ["a", "b"], "ab")
add("string.split", [STR, STR], ARR, ["a", "b"], ["a"])
add("regex.matchAll", [STR, STR], ARR, ["a", "a"], ["a"])
add(
    "regex.extract",
    [STR, STR, INT],
    {"type": "string", "nullable": True},
    ["a", "a"],
    "a",
)
add(
    "string.replace string.replaceAll regex.replace",
    [STR, STR, STR],
    STR,
    ["a", "a", "b"],
    "b",
)
add("string.padStart string.padEnd", [STR, INT, STR], STR, ["a", 1], "a")
for family, t, v in [("string", STR, "a"), ("array", ARR, [1])]:
    add(family + ".slice", [t, INT, {"type": "integer", "nullable": True}], t, [v], v)
add("array.first array.last", [ARR], ANY, [[1]], 1)
add("array.flat array.unique", [ARR], ARR, [[1]], [1])
add("array.includes", [ARR, ANY], BOOL, [[1], 1], True)
add("array.join", [{"type": "array", "items": STR}, STR], STR, [["a"], ","], "a")
add("array.concat", [ARR, ARR], ARR, [[1], []], [1])
add("array.chunk", [ARR, INT], ARR, [[1], 1], [[1]])
add("array.range", [INT, INT, INT], ARR, [0, 1], [0])
add("array.distinctBy array.pluck", [ARR, STR], ARR, [[], "x"], [])
add(
    "array.sortBy",
    [ARR, STR, {"type": "string", "enum": ["asc", "desc"]}],
    ARR,
    [[], "x"],
    [],
)
add("array.groupBy", [ARR, STR], OBJ, [[], "x"], {})
add(
    "array.sum array.min array.max array.avg",
    [{"type": "array", "items": NUM}],
    {"type": "number", "nullable": True},
    [[1]],
    1,
)
BUILTINS["array.sum"]["return_schema"] = NUM
assert BUILTINS.keys() == NAMES == SIGNATURES.keys()
