"""Task definition parser / normalized model.

A Task definition is always JSON. After validation the raw dict is wrapped in
TaskDefinition which provides normalized node/edge lookup helpers used by the
validator and the executor.
"""
from __future__ import annotations

from typing import Any, Optional

NODE_TYPES = {
    "start", "method", "condition.if", "condition.case", "loop",
    "parallel", "parallel.join", "subflow", "response", "end",
}
LEAF_NODE_TYPES = {"method", "response"}  # nodes that become Jobs
TERMINAL_NODE_TYPES = {"end"}
DEFAULT_TRIGGER_TYPES = ["api", "webhook", "schedule", "subflow"]
VALID_TRIGGER_TYPES = {"api", "webhook", "schedule", "subflow"}
HTTP_TRIGGER_TYPES = {"api", "webhook"}


class TaskDefinition:
    def __init__(self, raw: dict) -> None:
        self.raw = raw
        self.task_id: str = raw.get("task_id", "")
        self.version: str = raw.get("version", "")
        self.name: str = raw.get("name", "")
        self.description: str = raw.get("description", "")
        self.entry_node_id: str = raw.get("entry_node_id", "")
        self.input_schema: dict = raw.get("input_schema") or {}
        self.output_schema: dict = raw.get("output_schema") or {}
        self.settings: dict = raw.get("settings") or {}
        self.metadata: dict = raw.get("metadata") or {}
        self.trigger_types: list[str] = list(raw.get("trigger_types") or DEFAULT_TRIGGER_TYPES)
        self.nodes: dict[str, dict] = {n["node_id"]: n for n in raw.get("nodes", [])}
        self.edges: list[dict] = []
        for e in raw.get("edges", []):
            self.edges.append({
                "source": e["source"],
                "source_port": e.get("source_port") or "out",
                "target": e["target"],
                "target_port": e.get("target_port") or "in",
            })
        # outgoing edges indexed by (source, source_port)
        self.out_edges: dict[tuple[str, str], dict] = {}
        for e in self.edges:
            self.out_edges.setdefault((e["source"], e["source_port"]), e)
        # incoming edges indexed by target
        self.in_edges: dict[str, list[dict]] = {}
        for e in self.edges:
            self.in_edges.setdefault(e["target"], []).append(e)

    # --- settings -----------------------------------------------------------
    def timeout(self, default_timeout: int) -> int:
        return int(self.settings.get("timeout") or default_timeout)

    def max_nodes_executed(self, default_max: int) -> int:
        return int(self.settings.get("max_nodes_executed") or default_max)

    def max_execution_depth(self, engine_max: int) -> int:
        configured = int(self.settings.get("max_execution_depth") or engine_max)
        return max(1, min(configured, engine_max))

    # --- graph helpers ------------------------------------------------------
    def node(self, node_id: str) -> dict:
        return self.nodes[node_id]

    def node_type(self, node_id: str) -> str:
        return self.nodes[node_id]["node_type"]

    def config(self, node_id: str) -> dict:
        return self.nodes[node_id].get("config") or {}

    def out_edge(self, node_id: str, port: str = "out") -> Optional[dict]:
        return self.out_edges.get((node_id, port))

    def out_target(self, node_id: str, port: str = "out") -> Optional[str]:
        e = self.out_edge(node_id, port)
        return e["target"] if e else None

    def out_targets_by_port(self, node_id: str) -> dict[str, dict]:
        """Return ``{source_port: edge}`` for every outgoing edge of ``node_id``."""
        return {
            port: edge for (src, port), edge in self.out_edges.items()
            if src == node_id
        }

    def parallel_node(self, node_id: str) -> dict:
        return self.nodes[node_id]

    def join_for_parallel(self, parallel_node_id: str) -> Optional[str]:
        """Return the id of the parallel.join whose config.parallel_id points here."""
        matches = [
            nid for nid, n in self.nodes.items()
            if n["node_type"] == "parallel.join"
            and (n.get("config") or {}).get("parallel_id") == parallel_node_id
        ]
        return matches[0] if len(matches) == 1 else None

    def method_nodes(self) -> list[dict]:
        return [n for n in self.nodes.values() if n["node_type"] == "method"]

    def response_nodes(self) -> list[dict]:
        return [n for n in self.nodes.values() if n["node_type"] == "response"]

    def subflow_nodes(self) -> list[dict]:
        return [n for n in self.nodes.values() if n["node_type"] == "subflow"]

    def method_refs(self) -> list[tuple[str, str]]:
        refs: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for n in self.method_nodes():
            cfg = n.get("config") or {}
            key = (cfg.get("method_id"), cfg.get("method_version"))
            if key not in seen and key[0] and key[1]:
                seen.add(key)
                refs.append(key)  # type: ignore[arg-type]
        return refs

    def effective_trigger_types(self) -> list[str]:
        return self.trigger_types or list(DEFAULT_TRIGGER_TYPES)


def parse_definition(raw: dict) -> TaskDefinition:
    return TaskDefinition(raw)
