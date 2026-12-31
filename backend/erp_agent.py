"""Request-scoped tools. A model sees projections, never handles to ERP services."""
from dataclasses import dataclass
import json
import time
from typing import Any, Callable

from pydantic import BaseModel, ValidationError


class ToolError(ValueError):
    """A safe, actionable message for the planner. Never include a raw exception."""


@dataclass(frozen=True)
class Capability:
    args: type[BaseModel]
    description: str
    run: Callable[[Any], dict]


class Session:
    """Tools are supplied by the host for one principal and one request, not by the model."""

    def __init__(self, deadline, *, limit=24):
        self.deadline = deadline
        self.remaining = limit
        self.tools = {}
        self.seen = set()
        self._versions = {}

    def register(self, name, args, description, run):
        if name in self.tools:
            raise ValueError("duplicate capability")
        self.tools[name] = Capability(args, description, run)

    def catalog(self):
        return {name: tool.description for name, tool in self.tools.items()}

    def store(self, value):
        key = f"v{len(self._versions) + 1}"
        self._versions[key] = value
        return key

    def get(self, key):
        if key not in self._versions:
            raise ToolError("版本不存在。只能使用本轮工具实际返回的 ref，不得猜测或使用历史编号。")
        return self._versions[key]

    def execute(self, calls):
        """Validate the entire group before running any read or simulation."""
        if not isinstance(calls, list) or not 1 <= len(calls) <= min(4, self.remaining):
            raise ToolError("每轮查询 1 到 4 项，达到预算后请直接交付或追问。")
        pending = []
        for position, call in enumerate(calls, 1):
            if not isinstance(call, dict) or not isinstance(call.get("kind"), str):
                raise ToolError("查询项必须包含 kind。")
            name = call["kind"]
            tool = self.tools.get(name)
            if not tool:
                raise ToolError("该工具不可用。请使用本轮 tools 中的工具。")
            try:
                args = tool.args.model_validate({k:v for k,v in call.items() if k != "kind"})
            except ValidationError as exc:
                # Never echo model-supplied keys, input values or nested dictionary paths.
                issues = []
                for error in exc.errors(include_input=False, include_context=False, include_url=False)[:3]:
                    key = error["loc"][0] if error["loc"] else None
                    field = key if key in tool.args.model_fields else "未知字段"
                    issues.append(f"{field}: {error['type']}")
                raise ToolError(f"第 {position} 项 {name} 参数无效（{'；'.join(issues)}）。"
                                f"{tool.description}。整组尚未执行，请核对后一次返回完整请求。") from None
            request = {"kind": name, **args.model_dump(exclude_defaults=True)}
            signature = json.dumps(request, sort_keys=True)
            if signature in self.seen or any(key == signature for key, *_ in pending):
                raise ValueError("repeat")
            pending.append((signature, tool, args, request))
        results = []
        checkpoint = len(self._versions)
        try:
            for _, tool, args, request in pending:
                if time.monotonic() >= self.deadline:
                    raise TimeoutError
                self.remaining -= 1
                result = tool.run(args)
                results.append({"request": request, **result})
        except Exception:
            # A failed group returned no observations. Do not let a retry guess hidden refs.
            while len(self._versions) > checkpoint:
                self._versions.popitem()
            raise
        self.seen.update(key for key, *_ in pending)
        return results
