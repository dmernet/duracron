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


def render(context, inputs):
    template = (Path(__file__).parent / "templates/result.html").read_text(encoding="utf-8")
    return {"html": template.format(title=escape(inputs.get("title","Ready")),
                                   css=escape(context.assets.url("css/result.css")),
                                   image=escape(context.assets.url("mark.png")))}
