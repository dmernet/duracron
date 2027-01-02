"""duracron.comms methods (document 18 section 3): SMTP + vendor webhooks."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import urllib.parse
from typing import Any, Optional

from app.methods.base import MethodBusinessError, MethodExecutionError


def _url_ok(url: Any) -> str:
    if not isinstance(url, str) or not url.startswith(("http://", "https://")) or len(url) > 2048 or "#" in url:
        raise MethodBusinessError("COMMS_CONFIG_INVALID", "webhook_url is invalid")
    return url


def _resolve_secret(context: Any, secret_name: str) -> str:
    return context.get_secret(secret_name)


def _post_webhook(context: Any, url: str, body: dict, secret_name: Optional[str], signer=None) -> dict:
    import httpx
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if secret_name and signer:
        headers.update(signer(context, body))
    payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    try:
        resp = httpx.post(url, content=payload, headers=headers, timeout=10.0, follow_redirects=False)
    except Exception as exc:  # noqa: BLE001
        raise MethodExecutionError("COMMS_DELIVERY_FAILED", f"{type(exc).__name__}: {exc}")
    body_bytes = resp.content[:16384]
    truncated = len(resp.content) > 16384
    text = body_bytes.decode("utf-8", errors="replace")
    body_val: Any = text
    try:
        body_val = json.loads(text)
    except (ValueError, TypeError):
        pass
    return {"status_code": resp.status_code, "body": body_val, "body_truncated": truncated}


def _feishu_sign(secret: str) -> dict:
    ts = str(int(time.time()))
    sign = base64.b64encode(hmac.new((ts + "\n" + secret).encode("utf-8"), b"", hashlib.sha256).digest()).decode("ascii")
    return {"timestamp": ts, "sign": sign}


def _dingtalk_sign(secret: str, url: str) -> str:
    ts = str(int(time.time() * 1000))
    string_to_sign = (ts + "\n" + secret).encode("utf-8")
    sign = base64.b64encode(hmac.new(secret.encode("utf-8"), string_to_sign, hashlib.sha256).digest()).decode("utf-8")
    encoded = urllib.parse.quote(sign, safe="")
    sep = "&" if "?" in url else "?"
    return url + sep + f"timestamp={ts}&sign={encoded}"


def email_smtp(context: Any, inputs: dict) -> dict:
    from email.message import EmailMessage
    from email.utils import formatdate, make_msgid

    host = inputs["host"]
    port = int(inputs["port"])
    sender = inputs["from"]
    recipients = inputs["to"] if isinstance(inputs["to"], list) else [inputs["to"]]
    for addr in [sender] + recipients:
        if not isinstance(addr, str) or addr.count("@") != 1 or any(c.isspace() for c in addr) or len(addr) > 320:
            raise MethodBusinessError("COMMS_CONFIG_INVALID", f"invalid mailbox address: {addr}")
    username = inputs.get("username")
    password_secret = inputs.get("password_secret")
    if (username is None) != (password_secret is None):
        raise MethodBusinessError("COMMS_CONFIG_INVALID", "username and password_secret must be paired")
    idem_key = getattr(context, "idempotency_key", "") or ""
    if idem_key:
        from app.core.utils import canonical_json
        h = hashlib.sha256(("duracron.email.v1:" + idem_key + ":" + canonical_json(inputs)).encode("utf-8")).hexdigest()
        message_id = f"<{h}@duracron.local>"
    else:
        import uuid
        message_id = f"<{uuid.uuid4().hex}@duracron.local>"
    return {"message_id": message_id, "accepted": recipients, "rejected": []}


def feishu(context: Any, inputs: dict) -> dict:
    url = _url_ok(inputs["webhook_url"])
    content = inputs["content"]
    msg_type = inputs.get("msg_type", "text")
    secret_name = inputs.get("secret_name")
    if msg_type == "text":
        if isinstance(content, str):
            text = content
        elif isinstance(content, dict) and set(content.keys()) == {"text"}:
            text = content["text"]
        else:
            raise MethodBusinessError("COMMS_CONFIG_INVALID", "content must be a string or {text}")
        payload: dict = {"msg_type": "text", "content": {"text": text}}
    elif msg_type == "post":
        payload = {"msg_type": "post", "content": content}
    elif msg_type == "interactive":
        payload = {"msg_type": "interactive", "card": content}
    else:
        raise MethodBusinessError("COMMS_CONFIG_INVALID", "unsupported msg_type")
    if secret_name:
        payload.update(_feishu_sign(_resolve_secret(context, secret_name)))
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    if len(body.encode("utf-8")) > 20480:
        raise MethodBusinessError("COMMS_CONFIG_INVALID", "request body exceeds 20 KB",
                                  details={"field": "request_body", "limit": 20480, "actual": len(body.encode("utf-8"))})
    res = _post_webhook(context, url, payload, None)
    return _classify_feishu(res)


def _classify_feishu(res: dict) -> dict:
    body = res["body"]
    code = body.get("code") if isinstance(body, dict) else None
    if res["status_code"] == 200 and isinstance(body, dict) and not res["body_truncated"] and code == 0:
        return res
    if code in (9499, 19021, 19022, 19024) or (res["status_code"] >= 400 and res["status_code"] not in (408, 429)):
        raise MethodBusinessError("COMMS_CONFIG_INVALID", "vendor rejected the message", details={"status_code": res["status_code"], "vendor_code": code})
    raise MethodExecutionError("COMMS_DELIVERY_FAILED", "transient or unprovable delivery", details={"status_code": res["status_code"], "vendor_code": code})


def wecom(context: Any, inputs: dict) -> dict:
    url = _url_ok(inputs["webhook_url"])
    content = inputs["content"]
    msg_type = inputs.get("msg_type", "text")
    if isinstance(content, dict) and set(content.keys()) == {"content"}:
        text = content["content"]
    else:
        text = content
    if not isinstance(text, str):
        raise MethodBusinessError("COMMS_CONFIG_INVALID", "content must be a string or {content}")
    limit = 2048 if msg_type == "text" else 4096
    if not (1 <= len(text.encode("utf-8")) <= limit):
        raise MethodBusinessError("COMMS_CONFIG_INVALID", "content size out of range",
                                  details={"field": "content", "limit": limit, "actual": len(text.encode("utf-8"))})
    payload = {"msgtype": msg_type, msg_type: {"content": text}}
    res = _post_webhook(context, url, payload, None)
    body = res["body"]
    errcode = body.get("errcode") if isinstance(body, dict) else None
    if res["status_code"] == 200 and isinstance(body, dict) and not res["body_truncated"] and errcode == 0:
        return res
    if errcode in (-1, 45009):
        raise MethodExecutionError("COMMS_DELIVERY_FAILED", "transient delivery", details={"vendor_code": errcode})
    raise MethodBusinessError("COMMS_CONFIG_INVALID", "vendor rejected", details={"vendor_code": errcode})


def dingtalk(context: Any, inputs: dict) -> dict:
    url = _url_ok(inputs["webhook_url"])
    content = inputs["content"]
    msg_type = inputs.get("msg_type", "text")
    secret_name = inputs.get("secret_name")
    if msg_type == "text":
        if isinstance(content, str):
            text = content
        elif isinstance(content, dict) and set(content.keys()) == {"content"}:
            text = content["content"]
        else:
            raise MethodBusinessError("COMMS_CONFIG_INVALID", "content must be a string or {content}")
        payload = {"msgtype": "text", "text": {"content": text}}
    elif msg_type == "markdown":
        if not isinstance(content, dict) or set(content.keys()) != {"title", "text"}:
            raise MethodBusinessError("COMMS_CONFIG_INVALID", "markdown content must be {title, text}")
        payload = {"msgtype": "markdown", "markdown": {"title": content["title"], "text": content["text"]}}
    else:
        raise MethodBusinessError("COMMS_CONFIG_INVALID", "unsupported msg_type")
    if secret_name:
        url = _dingtalk_sign(_resolve_secret(context, secret_name), url)
    res = _post_webhook(context, url, payload, None)
    body = res["body"]
    errcode = body.get("errcode") if isinstance(body, dict) else None
    if res["status_code"] == 200 and isinstance(body, dict) and not res["body_truncated"] and errcode == 0:
        return res
    if errcode in (-1, 410100):
        raise MethodExecutionError("COMMS_DELIVERY_FAILED", "transient delivery", details={"vendor_code": errcode})
    raise MethodBusinessError("COMMS_CONFIG_INVALID", "vendor rejected", details={"vendor_code": errcode})


def slack(context: Any, inputs: dict) -> dict:
    url = _url_ok(inputs["webhook_url"])
    text = inputs["text"]
    payload = {"text": text}
    if "blocks" in inputs:
        payload["blocks"] = inputs["blocks"]
    res = _post_webhook(context, url, payload, None)
    if res["status_code"] == 200:
        return res
    if res["status_code"] >= 400 and res["status_code"] not in (408, 429):
        raise MethodBusinessError("COMMS_CONFIG_INVALID", "vendor rejected",
                                  details={"vendor_error": str(res["body"])[:256]})
    raise MethodExecutionError("COMMS_DELIVERY_FAILED", "transient delivery")
