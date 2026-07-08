"""YAML DAG workflow engine."""

from __future__ import annotations

import copy
from collections import defaultdict, deque
from typing import Any

import structlog

from runpilot.config.schema import WorkflowConfig
from runpilot.workflow.transforms import TRANSFORM_REGISTRY

log = structlog.get_logger()


class WorkflowEngine:
    def __init__(
        self,
        config: WorkflowConfig,
        services: dict[str, Any] | None = None,
    ) -> None:
        self._config = config
        # shared runtime services (e.g. "llm") that transforms may use
        self._services = services or {}
        self._order: list[str] = []
        self._graph: dict[str, list[str]] = {}
        self._transform_states: dict[str, dict[str, Any]] = defaultdict(dict)
        self._last_good: dict[str, list[dict[str, Any]]] = {}
        self._running = False
        self._validate_and_sort(config)

    def _validate_and_sort(self, config: WorkflowConfig) -> None:
        in_degree: dict[str, int] = {}
        graph: dict[str, list[str]] = defaultdict(list)
        for t in config.transforms:
            in_degree.setdefault(t.id, 0)
            for inp in t.inputs:
                graph[inp].append(t.id)
                in_degree[t.id] = in_degree.get(t.id, 0) + 1
                in_degree.setdefault(inp, 0)

        queue: deque[str] = deque(
            nid for nid, deg in in_degree.items() if deg == 0
        )
        order: list[str] = []
        while queue:
            node = queue.popleft()
            order.append(node)
            for child in graph[node]:
                in_degree[child] -= 1
                if in_degree[child] == 0:
                    queue.append(child)

        transform_ids = {t.id for t in config.transforms}
        if len(order) < len(in_degree):
            raise ValueError("Cycle detected in workflow DAG")

        self._order = [nid for nid in order if nid in transform_ids]
        self._graph = dict(graph)

    async def execute(
        self, readings: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        if not self._config.enabled:
            return readings

        transform_map = {t.id: t for t in self._config.transforms}
        results: dict[str, list[dict[str, Any]]] = {
            "__source__": copy.deepcopy(readings)
        }

        for tid in self._order:
            tcfg = transform_map[tid]
            fn = TRANSFORM_REGISTRY.get(tcfg.type)
            if not fn:
                log.warning("unknown_transform", type=tcfg.type, id=tid)
                continue

            inputs = tcfg.inputs or ["__source__"]
            input_data: list[dict[str, Any]] = []
            for inp in inputs:
                input_data.extend(
                    copy.deepcopy(results.get(inp, results.get("__source__", [])))
                )

            params = dict(tcfg.params)
            params.setdefault("_state", self._transform_states[tid])
            params.setdefault("_services", self._services)

            try:
                result = await fn(input_data, params)
                results[tid] = result
                self._last_good[tid] = result
            except Exception:
                log.exception("transform_error", transform_id=tid)
                if self._config.error_policy == "stop_workflow":
                    raise
                if (
                    self._config.error_policy == "use_last_good"
                    and tid in self._last_good
                ):
                    results[tid] = self._last_good[tid]
                else:
                    results[tid] = input_data

        if self._order:
            # merge every leaf's output so fan-out graphs don't drop branches
            leaves = [tid for tid in self._order if not self._graph.get(tid)]
            out: list[dict[str, Any]] = []
            for tid in leaves:
                out.extend(results.get(tid, []))
            if out or leaves:
                return out
            return results.get(self._order[-1], readings)
        return readings

    async def start(self) -> None:
        self._running = True
        log.info("workflow_started", workflow_id=self._config.id)

    async def stop(self) -> None:
        self._running = False
        log.info("workflow_stopped", workflow_id=self._config.id)

    def reload(self, new_config: WorkflowConfig) -> None:
        self._validate_and_sort(new_config)
        self._config = new_config
        self._transform_states.clear()
        self._last_good.clear()
        log.info("workflow_reloaded", workflow_id=new_config.id)

    @property
    def config(self) -> WorkflowConfig:
        return self._config

    @property
    def running(self) -> bool:
        return self._running
