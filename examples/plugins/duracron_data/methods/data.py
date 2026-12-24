"""duracron.data methods (document 18 section 4): CSV, XML, YAML parsing."""
from __future__ import annotations

import base64
import csv
import io
import re
from typing import Any

from app.methods.base import MethodBusinessError

_XML_NAMESPACE_RE = re.compile(r"^\{(.*)\}")


def csv_parse(context: Any, inputs: dict) -> dict:
    text = inputs["text"]
    delimiter = inputs.get("delimiter", ",")
    has_header = inputs.get("has_header", True)
    encoding = inputs.get("encoding", "utf-8")
    if not isinstance(delimiter, str) or len(delimiter) != 1:
        raise MethodBusinessError("CSV_INVALID", "delimiter must be exactly one character")
    if encoding == "utf-8-sig":
        text = text[1:] if text.startswith("\ufeff") else text
    try:
        rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    except csv.Error as exc:
        raise MethodBusinessError("CSV_INVALID", f"CSV parse error: {exc}")
    if has_header:
        if not rows:
            return {"rows": [], "columns": [], "row_count": 0}
        header = rows[0]
        if any(not h or header.count(h) > 1 for h in header):
            raise MethodBusinessError("CSV_INVALID", "header names must be non-empty and unique")
        out = []
        for r in rows[1:]:
            if not r and r == []:
                continue
            if len(r) != len(header):
                raise MethodBusinessError("CSV_INVALID", "inconsistent field count")
            out.append({h: v for h, v in zip(header, r)})
        return {"rows": out, "columns": header, "row_count": len(out)}
    if not rows:
        return {"rows": [], "columns": None, "row_count": 0}
    ncols = len(rows[0])
    for r in rows:
        if len(r) != ncols:
            raise MethodBusinessError("CSV_INVALID", "inconsistent field count")
    return {"rows": rows, "columns": None, "row_count": len(rows)}


def csv_emit(context: Any, inputs: dict) -> dict:
    rows = inputs["rows"]
    columns = inputs.get("columns")
    delimiter = inputs.get("delimiter", ",")
    include_header = inputs.get("include_header", True)
    if not isinstance(delimiter, str) or len(delimiter) != 1:
        raise MethodBusinessError("CSV_INVALID", "delimiter must be exactly one character")
    if not rows:
        return {"text": ""}
    all_obj = all(isinstance(r, dict) for r in rows)
    all_arr = all(isinstance(r, list) for r in rows)
    if not (all_obj or all_arr):
        raise MethodBusinessError("CSV_INVALID", "rows must be all objects or all arrays")
    out = io.StringIO()
    writer = csv.writer(out, delimiter=delimiter, lineterminator="\r\n")
    if all_obj:
        effective = columns if columns is not None else list(rows[0].keys())
        if include_header:
            writer.writerow(effective)
        for r in rows:
            writer.writerow([_csv_value(r.get(c)) for c in effective])
    else:
        if columns is not None:
            ncols = len(columns)
            if include_header:
                writer.writerow(columns)
        else:
            ncols = len(rows[0])
        for r in rows:
            if len(r) != ncols:
                raise MethodBusinessError("CSV_INVALID", "inconsistent field count")
            writer.writerow([_csv_value(v) for v in r])
    return {"text": out.getvalue()}


def _csv_value(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        import json
        return json.dumps(v, ensure_ascii=False, allow_nan=False)
    raise MethodBusinessError("CSV_INVALID", "nested values are not supported")


def xml_parse(context: Any, inputs: dict) -> dict:
    import xml.etree.ElementTree as ET
    text = inputs["text"]
    attr_prefix = inputs.get("attr_prefix", "@")
    text_key = inputs.get("text_key", "#text")
    if attr_prefix == text_key:
        raise MethodBusinessError("XML_INVALID", "attr_prefix must differ from text_key")
    if re.search(r"<!doctype|<!entity", text, re.IGNORECASE):
        raise MethodBusinessError("XML_DTD_FORBIDDEN", "DTD/entity declarations are forbidden")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise MethodBusinessError("XML_INVALID", f"XML parse error: {exc}")
    data = {_xml_key(root.tag): _convert_xml(root, attr_prefix, text_key)}
    return {"data": data}


def _xml_key(tag: str) -> str:
    m = _XML_NAMESPACE_RE.match(tag)
    return tag if not m else "{" + m.group(1) + "}" + tag[len(m.group(0)):]


def _convert_xml(el: Any, attr_prefix: str, text_key: str) -> Any:
    attrs = {attr_prefix + _xml_key(k): v for k, v in el.attrib.items()}
    children = list(el)
    direct_text = (el.text or "")
    has_content = bool(attrs) or bool(children)
    if not has_content:
        return direct_text or ""
    out = dict(attrs)
    for child in children:
        key = _xml_key(child.tag)
        val = _convert_xml(child, attr_prefix, text_key)
        if key in out:
            if not isinstance(out[key], list):
                out[key] = [out[key]]
            out[key].append(val)
        else:
            out[key] = val
    non_ws = direct_text.strip()
    if non_ws:
        out[text_key] = direct_text
    return out


def yaml_parse(context: Any, inputs: dict) -> dict:
    import yaml
    text = inputs["text"]
    multi = inputs.get("multi_document", False)
    try:
        loaded = list(yaml.safe_load_all(text))
    except yaml.YAMLError as exc:
        raise MethodBusinessError("YAML_INVALID", f"YAML parse error: {exc}")
    if not multi and len(loaded) > 1:
        raise MethodBusinessError("YAML_INVALID", "multiple documents are not allowed")
    converted = [_convert_yaml(v) for v in loaded]
    if multi:
        return {"documents": converted}
    return {"data": converted[0] if converted else None}


def _convert_yaml(v: Any) -> Any:
    import datetime
    import yaml
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            raise MethodBusinessError("YAML_INVALID", "non-finite float")
        return v
    if isinstance(v, (datetime.date, datetime.datetime)):
        return v.isoformat()
    if isinstance(v, bytes):
        return base64.b64encode(v).decode("ascii")
    if isinstance(v, list):
        return [_convert_yaml(x) for x in v]
    if isinstance(v, set):
        return sorted((_convert_yaml(x) for x in v), key=lambda x: __import__("json").dumps(x, sort_keys=True))
    if isinstance(v, dict):
        out = {}
        for k, val in v.items():
            if not isinstance(k, str):
                raise MethodBusinessError("YAML_INVALID", "non-string mapping key")
            out[k] = _convert_yaml(val)
        return out
    raise MethodBusinessError("YAML_INVALID", f"unsupported type: {type(v).__name__}")
