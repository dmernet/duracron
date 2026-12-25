// Same-origin fetch client for the response kit. Keep credentials in memory.
export async function readReport(base, onEvent, headers = {}, signal) {
  const first = await fetch(base + "/webhooks/demo/sse", {
    method: "POST", headers, signal, redirect: "error"
  });
  const id = first.headers.get("X-DuraCron-Stream-ID");
  const token = first.headers.get("X-DuraCron-Resume-Token");
  if (!first.ok || !id || !token) throw Error("Cannot start SSE " + first.status);
  let cursor = 0;
  const delays = [0, 1, 2, 4, 8, 15];
  for (const delay of delays) {
    signal?.throwIfAborted();
    let response = first;
    if (delay) {
      await new Promise(resolve => setTimeout(resolve, delay * 1000));
      const auth = new Headers(headers);
      auth.set("Last-Event-ID", String(cursor));
      auth.set("X-DuraCron-Resume-Token", token);
      try {
        response = await fetch(base + "/webhook-streams/" + encodeURIComponent(id),
          {headers: auth, signal, redirect: "error"});
      } catch (error) {
        signal?.throwIfAborted();
        continue;
      }
    }
    if (response.status === 204) return;
    if ([429, 503].includes(response.status)) {
      await response.body?.cancel();
      continue;
    }
    if (!response.ok) throw Error("Resume failed " + response.status);
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    try {
      while (true) {
        let chunk;
        try { chunk = await reader.read(); }
        catch (error) { signal?.throwIfAborted(); break; }
        if (chunk.done) break;
        buffer = (buffer + chunk.value).replaceAll("\r\n", "\n");
        let boundary;
        while ((boundary = buffer.indexOf("\n\n")) >= 0) {
          const lines = buffer.slice(0, boundary).split("\n");
          buffer = buffer.slice(boundary + 2);
          const values = key => lines.filter(s => s.startsWith(key + ":"))
            .map(s => s.slice(key.length + 1).replace(/^ /, ""));
          const seq = Number(values("id")[0]);
          if (!Number.isSafeInteger(seq) || seq <= cursor) continue;
          if (seq !== cursor + 1) throw Error("Missing event");
          const event = values("event")[0];
          await onEvent({seq, event, data: JSON.parse(values("data").join("\n"))});
          cursor = seq;
          if (event === "stream_error") throw Error("Producer failed");
          if (event === "done") return;
        }
      }
    } finally {
      await reader.cancel().catch(() => {});
    }
  }
  throw Error("Resume attempts exhausted");
}
