from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.editor.load import load_plan
from perfsage_jmeter_mcp.editor.models import parse_operations
from perfsage_jmeter_mcp.editor.ops import controllers, sampler, script, workload


@dataclass
class EditResult:
    path: Path
    summary: str
    ops_applied: list[str] = field(default_factory=list)
    xml: str = ""


_HANDLERS = {
    "set_workload": workload.apply_set_workload,
    "change_method": sampler.apply_change_method,
    "set_path": sampler.apply_set_path,
    "set_header": sampler.apply_set_header,
    "set_body": sampler.apply_set_body,
    "rename_sampler": sampler.apply_rename_sampler,
    "wrap_loop": controllers.apply_wrap_loop,
    "wrap_while": controllers.apply_wrap_while,
    "add_jsr223": script.apply_add_jsr223,
}


def edit_jmx(
    plan_path: Path | str,
    operations: list[dict[str, Any]],
    *,
    output_path: Path | str | None = None,
    overwrite: bool = False,
) -> EditResult:
    source = Path(plan_path)
    parsed = parse_operations(operations)
    plan = load_plan(source)

    if output_path is None:
        raise errors.ScriptGenerationError(
            attempted="edit jmx",
            failure="output_path is required",
            values={},
        )
    dest = Path(output_path)
    if dest.resolve() == source.resolve() and not overwrite:
        raise errors.ScriptGenerationError(
            attempted="edit jmx",
            failure="refusing to overwrite plan_path without overwrite=true",
            values={"plan_path": str(source)},
        )

    applied: list[str] = []
    for op in parsed:
        handler = _HANDLERS[op["op"]]
        applied.append(handler(plan, op))

    ET.indent(plan.root, space="  ")
    body = ET.tostring(plan.root, encoding="unicode")
    xml = f'<?xml version="1.0" encoding="UTF-8"?>\n{body}\n'
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(xml, encoding="utf-8")
    summary = "; ".join(applied)
    return EditResult(path=dest, summary=summary, ops_applied=applied, xml=xml)
