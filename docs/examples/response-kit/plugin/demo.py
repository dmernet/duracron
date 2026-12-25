from pathlib import Path
from html import escape


async def generate(context, inputs):
    writer = context.stream
    if writer is None:
        return {"preview": True, "count": 0}
    for index, part in enumerate(("Hello", " ", "world")):
        context.raise_if_cancelled()
        if writer.mode == "sse":
            await writer.emit("delta", {"index": index, "text": part})
        else:
            await writer.write(part)
        await context.sleep(0.25)
    return {"count": 3}


def private_template():
    return (Path(__file__).parent / "templates/result.html").read_bytes().decode("utf-8")


def format_page(context, inputs, template):
    import re

    if not isinstance(template, str):
        raise ValueError("Expected a text template")
    field = re.compile(r"\{(title|css|image)\}")
    literal = field.sub("", template)
    if set(field.findall(template)) != {"title", "css", "image"} or "{" in literal or "}" in literal:
        raise ValueError("Invalid page template")
    values = {
        "title": inputs.get("title", "Ready"),
        "css": context.assets.url("css/result.css"),
        "image": context.assets.url("mark.png"),
    }
    return {"html": field.sub(lambda match: escape(values[match[1]], quote=True), template)}


def render(context, inputs):
    return format_page(context, inputs, private_template())


def render_row(context, inputs):
    rows = inputs["template_rows"]
    if not isinstance(rows, list) or len(rows) > 1 or (
        rows and (not isinstance(rows[0], dict) or set(rows[0]) != {"body"})
    ):
        raise ValueError("Expected at most one template row")
    return format_page(context, inputs, rows[0]["body"] if rows else private_template())
