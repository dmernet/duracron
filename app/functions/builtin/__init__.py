"""Small deterministic dc1 value library. No engine or I/O capabilities."""

import base64
import html
import json
import math
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_EVEN
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit
from zoneinfo import ZoneInfo

from dateutil.relativedelta import relativedelta

from app.core.errors import EngineError

MISSING = object()
LIMIT = 10000


def require(ok, code="EXPRESSION_TYPE_ERROR"):
    if not ok:
        raise EngineError(code, "Invalid expression argument")


def number(v):
    return type(v) in (int, float, Decimal) and math.isfinite(v)


def lookup(obj, path, default=MISSING):
    for k in path.split("."):
        if isinstance(obj, dict) and k in obj:
            obj = obj[k]
        elif isinstance(obj, list) and k.isdigit() and int(k) < len(obj):
            obj = obj[int(k)]
        else:
            return default
    return obj


def convert(v, kind):
    require(v is not None and type(v) in (bool, int, float, str, Decimal))
    if kind == "string":
        return str(v).lower() if type(v) is bool else str(v)
    if kind == "boolean":
        require(type(v) is bool or v in ("true", "false"))
        return v is True or v == "true"
    require(type(v) is not bool and kind in ("float", "decimal", "integer"))
    dec = Decimal(str(v))
    require(dec.is_finite() and abs(dec.adjusted()) <= 308)
    if kind == "integer":
        require(dec == dec.to_integral_value())
        return int(dec)
    return float(dec) if kind == "float" else dec


def map_fields(data, rules):
    require(isinstance(rules, dict), "FIELD_MAPPING_INVALID")
    rows = data if isinstance(data, list) else [data]
    result = []
    require(len(rows) * max(1, len(rules)) <= 100000, "EXPRESSION_LIMIT_EXCEEDED")
    for n, row in enumerate(rows):
        require(isinstance(row, dict), "FIELD_MAPPING_INVALID")
        out = {}
        for dest, rule in rules.items():
            try:
                if isinstance(rule, str):
                    rule = {"paths": [rule]}
                require(
                    dest
                    and isinstance(rule, dict)
                    and set(rule) <= {"paths", "default", "required", "convert"}
                )
                paths = rule["paths"]
                require(isinstance(paths, list) and paths and type(rule.get("required", False)) is bool)
                require(not (rule.get("required") and "default" in rule))
                require(
                    all(
                        isinstance(p, str) and re.fullmatch(r"[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*", p)
                        for p in paths
                    )
                )
                for path in paths:
                    value = lookup(row, path)
                    if value is not MISSING:
                        break
                if value is MISSING:
                    require(not rule.get("required"))
                    if "default" not in rule:
                        continue
                    value = rule["default"]
                if "convert" in rule:
                    value = convert(value, rule["convert"])
                    if isinstance(value, Decimal):
                        value = str(value)
                out[dest] = value
            except (KeyError, ValueError, TypeError, EngineError, ArithmeticError) as exc:
                raise EngineError(
                    "FIELD_MAPPING_INVALID",
                    "Invalid field mapping",
                    details=[{"index": n, "destination": dest}],
                ) from exc
        result.append(out)
    return result if isinstance(data, list) else result[0]


def units(s):
    return s.encode("utf-16-le", "surrogatepass")


def slice_value(s, start=0, end=None):
    if isinstance(s, str):
        a, b, _ = slice(start, end).indices(len(units(s)) // 2)
        return units(s)[2 * a : 2 * b].decode("utf-16-le")
    return s[start:end]


def string_call(fn, s, *args):
    require(isinstance(s, str))
    if fn in ("trim", "trimStart", "trimEnd", "toUpperCase", "toLowerCase"):
        return {
            "trim": str.strip,
            "trimStart": str.lstrip,
            "trimEnd": str.rstrip,
            "toUpperCase": str.upper,
            "toLowerCase": str.lower,
        }[fn](s)
    if fn == "slice":
        return slice_value(s, *args)
    if fn.startswith("pad"):
        n = args[0]
        require(type(n) is int and 0 <= n <= 1048576)
        pad = args[1] if len(args) > 1 else " "
        if not pad or n <= len(s):
            return s
        fill = (pad * ((n - len(s)) // len(pad) + 1))[: n - len(s)]
        return fill + s if fn == "padStart" else s + fill
    require(all(isinstance(x, str) for x in args))
    if fn == "concat":
        return s + "".join(args)
    key = args[0]
    if fn in ("replace", "replaceAll", "split"):
        require(key)
        if fn == "split":
            require(s.count(key) < LIMIT, "EXPRESSION_LIMIT_EXCEEDED")
            return s.split(key)
        n = s.count(key) if fn == "replaceAll" else 1
        require(len(args[1]) * n <= 1048576, "EXPRESSION_LIMIT_EXCEEDED")
        return s.replace(key, args[1], n)
    if fn == "indexOf":
        i = s.find(key)
        return len(units(s[:i])) // 2 if i >= 0 else -1
    return {"startsWith": str.startswith, "endsWith": str.endswith, "includes": str.__contains__}[fn](s, key)


def array_call(fn, a, *args):
    if fn == "range":
        r = range(a, *args)
        require(len(r) <= LIMIT, "EXPRESSION_LIMIT_EXCEEDED")
        return list(r)
    require(isinstance(a, list) and len(a) <= LIMIT)
    if fn in ("first", "last"):
        return a[0 if fn == "first" else -1] if a else None
    if fn == "slice":
        return slice_value(a, *args)
    if fn == "concat":
        return a + args[0]
    if fn == "flat":
        return [v for x in a for v in (x if isinstance(x, list) else [x])]
    if fn == "join":
        require(len(args[0]) * len(a) <= 1048576, "EXPRESSION_LIMIT_EXCEEDED")
        return args[0].join(a)
    if fn == "includes":
        return any(type(x) == type(args[0]) and x == args[0] for x in a)
    if fn == "chunk":
        n = args[0]
        require(type(n) is int and n > 0)
        return [a[i : i + n] for i in range(0, len(a), n)]
    if fn in ("min", "max", "sum", "avg"):
        require(all(number(x) for x in a))
        if not a:
            return 0 if fn == "sum" else None
        return {"min": min, "max": max, "sum": sum, "avg": lambda x: sum(x) / len(x)}[fn](a)
    keys = [lookup(v, args[0]) for v in a] if args and args[0] is not None else a
    require(all(v is not MISSING for v in keys))
    if fn == "pluck":
        return keys
    if fn == "sortBy":
        direction = args[1] if len(args) > 1 else "asc"
        require(
            direction in ("asc", "desc")
            and (all(number(x) for x in keys) or all(isinstance(x, str) for x in keys))
        )
        return [a[i] for i in sorted(range(len(a)), key=keys.__getitem__, reverse=direction == "desc")]
    result = {}
    for k, v in zip(keys, a):
        if fn == "groupBy":
            require(isinstance(k, str))
            result.setdefault(k, []).append(v)
        else:
            result.setdefault((type(k), k), v)
    return result if fn == "groupBy" else list(result.values())


TOKENS = {"YYYY": "%Y", "MM": "%m", "DD": "%d", "HH": "%H", "mm": "%M", "ss": "%S", "SSS": "%f", "Z": "%z"}


def date_call(fn, args, now):
    if fn == "now":
        return now
    v, *rest = args
    if fn == "fromTimestamp":
        return datetime.fromtimestamp(v, now.tzinfo)
    if fn in ("format", "parse"):
        fmt = rest[0]
        require("%" not in fmt and len(fmt) <= 256)
        parts = re.split("(" + "|".join(TOKENS) + ")", fmt)
        require(all(x in TOKENS or not re.search("[A-Za-z]", x) for x in parts))
        if fn == "format":
            return "".join(
                v.strftime(TOKENS[p])[:3]
                if p == "SSS"
                else v.isoformat()[-6:]
                if p == "Z"
                else v.strftime(TOKENS[p])
                if p in TOKENS
                else p
                for p in parts
            )
        dt = datetime.strptime(v, "".join(TOKENS.get(p, p) for p in parts))
        if dt.tzinfo:
            return dt
        a = dt.replace(tzinfo=now.tzinfo)
        require(a.utcoffset() == a.replace(fold=1).utcoffset())
        return a
    require(isinstance(v, datetime))
    if fn == "timestamp":
        return v.timestamp()
    if fn == "toTimezone":
        return v.astimezone(ZoneInfo(rest[0]))
    if fn == "diff":
        return int((v.timestamp() - rest[0].timestamp()) / {"hour": 3600, "minute": 60, "second": 1}[rest[1]])
    unit = rest[-1]
    require(unit in ("year", "quarter", "month", "week", "day", "hour", "minute", "second"))
    if fn == "add":
        n = rest[0]
        require(type(n) is int)
        if unit in ("hour", "minute", "second"):
            return (v.astimezone(timezone.utc) + timedelta(**{unit + "s": n})).astimezone(v.tzinfo)
        return v + relativedelta(**({"months": 3 * n} if unit == "quarter" else {unit + "s": n}))
    t = v.replace(microsecond=0)
    if unit != "second":
        t = t.replace(second=0)
    if unit not in ("second", "minute"):
        t = t.replace(minute=0)
    if unit not in ("second", "minute", "hour"):
        t = t.replace(hour=0)
    if unit in ("month", "year", "quarter"):
        t = t.replace(day=1)
    if unit == "year":
        t = t.replace(month=1)
    if unit == "quarter":
        t = t.replace(month=(t.month - 1) // 3 * 3 + 1)
    if unit == "week":
        t -= timedelta(days=t.weekday())
    return t if fn == "startOf" else date_call("add", [t, 1, unit], now) - timedelta(milliseconds=1)


def strict_object(pairs):
    d = dict(pairs)
    require(len(pairs) == len(d))
    return d


def decimal_round(v, p):
    require(type(p) is int and 0 <= p <= 18)
    return Decimal(str(v)).quantize(Decimal(1).scaleb(-p), rounding=ROUND_HALF_EVEN)


CALLS = {
    "Math.abs": abs,
    "Math.round": lambda v: math.floor(v + 0.5),
    "Math.ceil": math.ceil,
    "Math.floor": math.floor,
    "Math.max": lambda *a: max(a),
    "Math.min": lambda *a: min(a),
    "decimal.round": lambda v, p: float(decimal_round(v, p)),
    "decimal.format": lambda v, p: format(decimal_round(v, p), "f"),
    "JSON.parse": lambda s: json.loads(s, object_pairs_hook=strict_object),
    "JSON.stringify": lambda v: json.dumps(v, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
    "object.mapFields": map_fields,
    "object.get": lambda o, p, d=None: lookup(o, p, d),
    "object.has": lambda o, p: lookup(o, p) is not MISSING,
    "object.keys": lambda o: list(o.keys()),
    "object.values": lambda o: list(o.values()),
    "object.merge": lambda a, b: {**a, **b},
    "object.pick": lambda o, k: {x: o[x] for x in k if x in o},
    "object.omit": lambda o, k: {x: v for x, v in o.items() if x not in k},
    "value.isMissing": lambda v: v is MISSING,
    "value.isNull": lambda v: v is None,
    "value.isEmpty": lambda v: isinstance(v, (str, list, dict)) and len(v) == 0,
    "value.isBlank": lambda v: isinstance(v, str) and not v.strip(),
    "value.typeOf": lambda v: {
        str: "string",
        dict: "object",
        list: "array",
        bool: "boolean",
        type(None): "null",
        int: "number",
        float: "number",
        Decimal: "decimal",
    }[type(v)],
    "html.escape": html.escape,
    "base64.encode": lambda v: base64.b64encode(v.encode()).decode(),
    "base64.decode": lambda v: base64.b64decode(v, validate=True).decode(),
    "url.encode": lambda v: quote(v, safe=""),
    "url.decode": lambda v: unquote(v, errors="strict"),
    "url.parse": lambda v: dict(urlsplit(v)._asdict()),
    "url.buildQuery": lambda v: urlencode(list(map(tuple, v))),
    "url.parseQuery": lambda v: [list(p) for p in parse_qsl(v, keep_blank_values=True, max_num_fields=LIMIT)],
}
for kind in ("String", "Integer", "Float", "Boolean", "Decimal"):
    CALLS["convert.to" + kind] = (lambda k: lambda v: convert(v, k))(kind.lower())

FAMILIES = {
    "date": "now parse format add diff startOf endOf toTimezone timestamp fromTimestamp",
    "string": "trim trimStart trimEnd toUpperCase toLowerCase includes startsWith endsWith indexOf slice replace replaceAll split concat padStart padEnd",
    "array": "first last slice concat flat includes join unique distinctBy pluck sortBy groupBy chunk range sum avg min max",
}
NAMES = (
    set(CALLS)
    | {k + "." + name for k, names in FAMILIES.items() for name in names.split()}
    | {"value.coalesce", "convert.toDate"}
)


def regex_call(fn, subject, pattern, arg=0):
    import regex

    require(isinstance(subject, str) and isinstance(pattern, str))
    require(len(pattern.encode()) <= 512 and len(subject.encode()) <= 65536, "EXPRESSION_LIMIT_EXCEEDED")
    try:
        rx = regex.compile(pattern)
        if fn == "extract":
            require(type(arg) is int and 0 <= arg <= rx.groups)
        if fn in ("extract", "test"):
            m = rx.search(subject, timeout=0.05)
            if fn == "test":
                return m is not None
            return m.group(arg) if m else None
        result = []
        offset = 0
        size = 0
        for i, m in enumerate(rx.finditer(subject, timeout=0.05)):
            size += len(m.group()) if fn == "matchAll" else len(arg)
            require(i < 1000 and size <= 1048576, "EXPRESSION_LIMIT_EXCEEDED")
            if fn == "matchAll":
                result.append(m.group())
            else:
                result.extend([subject[offset : m.start()], arg])
                offset = m.end()
        return result if fn == "matchAll" else "".join(result) + subject[offset:]
    except TimeoutError as exc:
        raise EngineError("EXPRESSION_LIMIT_EXCEEDED", "Regex deadline exceeded") from exc
    except regex.error as exc:
        raise EngineError("EXPRESSION_VALUE_INVALID", "Invalid regular expression") from exc


for operation in ("extract", "matchAll", "test", "replace"):
    CALLS["regex." + operation] = (lambda name: lambda *args: regex_call(name, *args))(operation)
    NAMES.add("regex." + operation)


# Signature groups share the same argument contract across publication and preview.
SIGNATURES = {}
for arguments, names in {
    "": "date.now",
    "value": """Math.abs Math.round Math.ceil Math.floor JSON.parse JSON.stringify object.keys object.values
    value.isMissing value.isNull value.isEmpty value.isBlank value.typeOf html.escape base64.encode base64.decode
    url.encode url.decode url.parse url.buildQuery url.parseQuery convert.toString convert.toInteger convert.toFloat
    convert.toBoolean convert.toDecimal date.fromTimestamp date.timestamp string.trim string.trimStart string.trimEnd
    string.toUpperCase string.toLowerCase array.first array.last array.flat array.unique array.sum array.avg array.min array.max""",
    "value,...values": "Math.max Math.min value.coalesce",
    "value,places": "decimal.round decimal.format",
    "data,rules": "object.mapFields",
    "object,path,default?": "object.get",
    "object,path": "object.has",
    "object,other": "object.merge",
    "object,keys": "object.pick object.omit",
    "value,format": "date.parse date.format convert.toDate",
    "date,amount,unit": "date.add",
    "date,other,unit": "date.diff",
    "date,unit": "date.startOf date.endOf",
    "date,zone": "date.toTimezone",
    "value,search": "string.includes string.startsWith string.endsWith string.indexOf array.includes",
    "value,start?,end?": "string.slice array.slice",
    "text,search,replacement": "string.replace string.replaceAll",
    "text,separator": "string.split",
    "text,...parts": "string.concat",
    "text,length,padding?": "string.padStart string.padEnd",
    "list,other": "array.concat",
    "list,separator": "array.join",
    "list,path": "array.distinctBy array.pluck array.groupBy",
    "list,path,direction?": "array.sortBy",
    "list,size": "array.chunk",
    "start,stop,step?": "array.range",
    "text,pattern,group?": "regex.extract",
    "text,pattern": "regex.test regex.matchAll",
    "text,pattern,replacement": "regex.replace",
}.items():
    for name in names.split():
        SIGNATURES[name] = arguments.split(",") if arguments else []


def accepts(name, n):
    params = SIGNATURES[name]
    return sum(not p.endswith("?") and not p.startswith("...") for p in params) <= n and (
        n <= len(params) or bool(params and params[-1].startswith("..."))
    )
