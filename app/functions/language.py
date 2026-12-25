"""dc1 parser. All names are static and user values never become source."""

import json
import math
import operator
import re
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from app.core.errors import EngineError
from .builtin import (
    MISSING,
    CALLS,
    NAMES,
    number,
    require,
    units,
    slice_value,
    string_call,
    array_call,
    date_call,
)

TOKEN = re.compile(
    r"""\s*(?:([A-Za-z_]\w*)|(\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)|("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')|(===|!==|\?\.|\?\?|&&|\|\||<=|>=|[.:,?+*/%!<>\[\]{}()-]))""",
    re.ASCII,
)
PREC = {
    op: i
    for i, ops in enumerate(("", "?? ||", "&&", "=== !==", "< <= > >=", "+ -", "* / %"))
    for op in ops.split()
}
ROOTS = {"input", "run", "nodes", "loop", "parallel", "subflow"}
OPS = {
    "+": operator.add,
    "-": operator.sub,
    "*": operator.mul,
    "/": operator.truediv,
    "%": math.fmod,
    "<": operator.lt,
    ">": operator.gt,
    "<=": operator.le,
    ">=": operator.ge,
}
FORBIDDEN = {"__proto__", "prototype", "constructor"}
ALIASES = {n.split(".")[1] for n in NAMES if n.startswith(("array.", "string.", "date."))} - {
    "range",
    "now",
    "parse",
    "fromTimestamp",
}


def literal(s):
    if s.startswith("'"):
        s = '"' + s[1:-1].replace(r"\'", "'").replace('"', r"\"") + '"'
    return json.loads(s)


class Parser:
    def __init__(self, s, pos):
        self.s = s
        self.pos = self.start = pos
        self.count = 0
        self.next()

    def error(self):
        raise EngineError("EXPRESSION_INVALID", f"Invalid expression at offset {self.pos}")

    def next(self):
        value = getattr(self, "token", "")
        m = TOKEN.match(self.s, self.pos)
        if not m:
            self.error()
        self.token = m.group().strip()
        self.kind = m.lastindex
        self.pos = m.end()
        self.count += 1
        require(self.count <= 1024 and self.pos - self.start <= 8192, "EXPRESSION_LIMIT_EXCEEDED")
        return value

    def take(self, t):
        if self.token == t:
            self.next()
            return True
        return False

    def expect(self, t):
        if not self.take(t):
            self.error()

    def args(self, end):
        args = []
        if not self.take(end):
            while True:
                args.append(self.expr())
                if self.take(end):
                    break
                self.expect(",")
        return args

    def expr(self, minimum=0):
        if self.take("("):
            node = ("group", self.expr())
            self.expect(")")
        elif self.take("["):
            node = ("list", self.args("]"))
        elif self.take("{"):
            d = {}
            if not self.take("}"):
                while True:
                    key = literal(self.next()) if self.kind == 3 else self.next()
                    if key in d or key in FORBIDDEN:
                        self.error()
                    self.expect(":")
                    d[key] = self.expr()
                    if self.take("}"):
                        break
                    self.expect(",")
            node = ("object", d)
        elif self.token in ("-", "!"):
            node = ("unary", self.next(), self.expr(7))
        elif self.kind in (2, 3) or self.token in ("true", "false", "null"):
            node = ("literal", literal(self.next()))
        elif self.kind == 1:
            name = self.next()
            if name in ROOTS:
                node = ("root", name)
            else:
                if name == "now":
                    name = "date.now"
                else:
                    self.expect(".")
                    name += "." + self.next()
                from .registry import RESERVED

                require(name in NAMES or name.split(".")[0] not in RESERVED, "FUNCTION_NOT_FOUND")
                self.expect("(")
                node = ("call", name, self.args(")"))
        else:
            self.error()
        while self.token in (".", "?.", "["):
            optional = self.take("?.")
            if self.take("["):
                key = literal(self.next())
                if not isinstance(key, str) and not (type(key) is int and key >= 0):
                    self.error()
                self.expect("]")
            else:
                if not optional:
                    self.expect(".")
                if self.kind != 1:
                    self.error()
                key = self.next()
                if self.take("("):
                    if optional or key not in ALIASES:
                        self.error()
                    node = ("receiver", key, [node, *self.args(")")])
                    continue
            if key in FORBIDDEN:
                self.error()
            node = ("get", node, key, optional)
        while PREC.get(self.token, -1) >= minimum:
            op = self.next()
            right = self.expr(PREC[op] + 1)
            for part in (node, right):
                if part[0] == "binary" and (
                    (op == "??" and part[1] in ("&&", "||")) or (op in ("&&", "||") and part[1] == "??")
                ):
                    self.error()
            node = ("binary", op, node, right)
        if not minimum and self.take("?"):
            yes = self.expr()
            self.expect(":")
            node = ("if", node, yes, self.expr())
        return node


def parts(s):
    i = 0
    while i < len(s):
        j = s.find("${", i)
        if j < 0:
            yield s[i:]
            break
        if j > i and s[j - 1] == "$":
            yield s[i : j - 1] + "${"
            i = j + 2
            continue
        if j > i:
            yield s[i:j]
        p = Parser(s, j + 2)
        tree = p.expr()
        if p.token != "}":
            p.error()
        yield tree
        i = p.pos


def boolean(v):
    require(type(v) is bool)
    return v


class Evaluation:
    def __init__(self, settings, instant, cancelled=None):
        self.settings = settings
        self.instant = instant
        self.cancelled = cancelled
        self.budget = 100000

    def check_cancelled(self):
        if self.cancelled is not None and self.cancelled():
            raise EngineError("RUN_CANCELLED", "Expression evaluation cancelled")

    def call(self, name, args):
        from .builtin import accepts

        self.check_cancelled()
        if name in NAMES:
            require(accepts(name, len(args)), "FUNCTION_ARGUMENT_INVALID")
        family, fn = name.split(".")
        self.budget -= sum(len(v) for v in args if isinstance(v, (dict, list)))
        require(self.budget >= 0, "EXPRESSION_LIMIT_EXCEEDED")
        if family == "Math":
            require(all(number(v) for v in args))
        if name == "convert.toDate":
            fn, family = "parse", "date"
        if family == "date":
            require(self.instant is not None, "EXPRESSION_VALUE_INVALID")
            return date_call(
                fn,
                args,
                datetime.fromtimestamp(
                    self.instant, ZoneInfo(self.settings.get("expression_timezone", "UTC"))
                ),
            )
        if family == "array":
            return array_call(fn, *args)
        if family == "string":
            return string_call(fn, *args)
        if name not in NAMES:
            from .registry import resolve

            binding = self.settings.get("_bindings", {}).get(name)
            require(binding, "FUNCTION_NOT_FOUND")
            value = resolve(binding, args, cancelled=self.cancelled, remaining=self.budget)
            self.budget -= len(json.dumps(value, allow_nan=False, ensure_ascii=False))
            require(self.budget >= 0, "EXPRESSION_LIMIT_EXCEEDED")
            return value
        return CALLS[name](*args)

    def eval(self, node, root, depth=0, missing=False):
        self.budget -= 1
        require(depth < 32 and self.budget >= 0, "EXPRESSION_LIMIT_EXCEEDED")
        self.check_cancelled()

        def ev(n, opt=False):
            return self.eval(n, root, depth + 1, opt)

        kind, x, *xs = node
        if kind == "literal":
            return x
        if kind == "root":
            require(x in root, "CONTEXT_REF_NOT_FOUND")
            return root[x]
        if kind == "group":
            return ev(x, missing)
        if kind == "list":
            return self._eval_children(x, ev)
        if kind == "object":
            return self._eval_map(x, ev)
        if kind == "get":
            key, opt = xs
            v = ev(x, missing or opt)
            if v is MISSING or (v is None and opt):
                return MISSING
            if isinstance(v, (str, list)) and key == "length":
                return len(units(v)) // 2 if isinstance(v, str) else len(v)
            if isinstance(v, dict):
                value = v.get(key, MISSING)
            elif isinstance(v, (str, list)) and type(key) is int:
                value = (
                    (v[key] if isinstance(v, list) else slice_value(v, key, key + 1))
                    if key < (len(v) if isinstance(v, list) else len(units(v)) // 2)
                    else MISSING
                )
            else:
                raise EngineError("EXPRESSION_TYPE_ERROR", "Invalid member access")
            require(value is not MISSING or missing or opt, "CONTEXT_REF_NOT_FOUND")
            return value
        if kind == "if":
            return ev(xs[0] if boolean(ev(x)) else xs[1])
        if kind == "unary":
            a = ev(xs[0])
            if x == "!":
                return not boolean(a)
            require(number(a))
            return -a
        if kind == "binary":
            a = ev(xs[0], x == "??")
            if x == "??":
                return ev(xs[1]) if a is MISSING or a is None else a
            if x == "&&":
                return boolean(a) and boolean(ev(xs[1]))
            if x == "||":
                return boolean(a) or boolean(ev(xs[1]))
            b = ev(xs[1])
            numeric = number(a) and number(b)
            if x in ("===", "!=="):
                require(not isinstance(a, (list, dict)) and not isinstance(b, (list, dict)))
                return ((numeric or type(a) == type(b)) and a == b) == (x == "===")
            require(numeric or x in ("+", "<", ">", "<=", ">=") and isinstance(a, str) and isinstance(b, str))
            if x == "+" and isinstance(a, str):
                require(len(a) + len(b) <= 1048576, "EXPRESSION_LIMIT_EXCEEDED")
            if numeric:
                require(abs(a) < 1e308 and abs(b) < 1e308, "EXPRESSION_LIMIT_EXCEEDED")
            return OPS[x](a, b)
        if x == "value.coalesce":
            for child in xs[0]:
                a = ev(child, True)
                if a is not None and a is not MISSING:
                    return a
            return None
        args = [ev(n, x == "value.isMissing") for n in xs[0]]
        if kind == "receiver":
            x = {str: "string", list: "array", datetime: "date"}[type(args[0])] + "." + x
            require(x in NAMES, "FUNCTION_NOT_FOUND")
        return self.call(x, args)

    def render(self, s, root):
        try:
            pieces = list(parts(s))
            values = []
            misses = None
            for p in pieces:
                if isinstance(p, str):
                    values.append(p)
                    continue
                try:
                    values.append(self.eval(p, root))
                except Exception as exc:
                    from .registry import NeedValue, collect_needs
                    if not isinstance(exc, NeedValue):
                        raise
                    misses = exc if misses is None else collect_needs(misses, exc)
                    values.append(None)
            if misses is not None:
                raise misses
            if len(values) == 1:
                value = values[0]
            else:
                require(all(type(v) in (str, int, float, bool) for v in values))
                value = "".join(v if isinstance(v, str) else json.dumps(v) for v in values)
            require(
                len(json.dumps(value, allow_nan=False, ensure_ascii=False).encode()) <= 1048576,
                "EXPRESSION_LIMIT_EXCEEDED",
            )
            return value
        except EngineError:
            raise
        except (
            KeyError,
            TypeError,
            ValueError,
            IndexError,
            OverflowError,
            ArithmeticError,
            RecursionError,
        ) as exc:
            raise EngineError("EXPRESSION_VALUE_INVALID", "Cannot evaluate expression") from exc

    def _eval_children(self, children, ev):
        result = []
        misses = None
        for n in children:
            try:
                result.append(ev(n))
            except Exception as exc:
                from .registry import NeedValue, collect_needs
                if not isinstance(exc, NeedValue):
                    raise
                misses = exc if misses is None else collect_needs(misses, exc)
                result.append(None)
        if misses is not None:
            raise misses
        return result

    def _eval_map(self, items, ev):
        result = {}
        misses = None
        for k, n in items.items():
            try:
                result[k] = ev(n)
            except Exception as exc:
                from .registry import NeedValue, collect_needs
                if not isinstance(exc, NeedValue):
                    raise
                misses = exc if misses is None else collect_needs(misses, exc)
                result[k] = None
        if misses is not None:
            raise misses
        return result


def validate_source(value, field="config"):
    if isinstance(value, dict):
        for k, v in value.items():
            yield from validate_source(v, field + "." + k)
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from validate_source(v, f"{field}[{i}]")
    elif isinstance(value, str) and "${" in value:
        try:
            list(parts(value))
        except EngineError as exc:
            yield field, exc.code, exc.message
        except (ValueError, RecursionError, TypeError):
            yield field, "EXPRESSION_INVALID", "Invalid expression"


def predicate(value):
    try:
        p = list(parts(value))
        return len(p) == 1 and isinstance(p[0], tuple)
    except (ValueError, TypeError, EngineError, RecursionError):
        return False


def check_materialized(template, result):
    """Only a literal reference at the same authored location can request a capability."""
    if isinstance(result, dict):
        if "$secret" in result or "$artifact" in result:
            require(template == result, "EXPRESSION_INVALID")
        for k, v in result.items():
            check_materialized(template.get(k) if isinstance(template, dict) else None, v)
    elif isinstance(result, list):
        for i, v in enumerate(result):
            check_materialized(template[i] if isinstance(template, list) and i < len(template) else None, v)
