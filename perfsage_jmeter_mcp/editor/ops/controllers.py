from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any

from perfsage_jmeter_mcp.editor.tree import (
    LoadedPlan,
    index_samplers,
    resolve_targets,
    wrap_pair,
)
from perfsage_jmeter_mcp.generator import elements


def apply_wrap_loop(plan: LoadedPlan, op: dict[str, Any]) -> str:
    loops = int(op["loops"])
    refs = resolve_targets(
        plan.samplers,
        op["_selector"],
        match_all=op["_selector"].match == "all",
    )
    for ref in refs:
        wrapper = elements.loop_controller(loops, name=f"Loop {ref.name}")
        wrap_pair(ref.parent_hash_tree, ref.element, ref.hash_tree, wrapper)
    plan.samplers = index_samplers(plan.tg_hash_tree)
    return f"wrap_loop loops={loops} on {len(refs)} target(s)"


def apply_wrap_while(plan: LoadedPlan, op: dict[str, Any]) -> str:
    condition = str(op["condition"])
    max_loops = int(op.get("max_loops", 100))
    refs = resolve_targets(
        plan.samplers,
        op["_selector"],
        match_all=op["_selector"].match == "all",
    )
    guard = (
        f"int n = Integer.parseInt(vars.get('perfsage_while') ?: '0');\n"
        f"if (n >= {max_loops}) {{ prev.setStopThread(true); }}\n"
        f"vars.put('perfsage_while', String.valueOf(n + 1));\n"
    )
    for ref in refs:
        wrapper = elements.while_controller(
            condition, name=f"While {ref.name} (max {max_loops})"
        )
        new_tree = wrap_pair(ref.parent_hash_tree, ref.element, ref.hash_tree, wrapper)
        pre = elements.jsr223_preprocessor(
            guard, language="groovy", name="While max_loops guard"
        )
        new_tree.insert(0, pre)
        new_tree.insert(1, ET.Element("hashTree"))
    plan.samplers = index_samplers(plan.tg_hash_tree)
    return f"wrap_while condition={condition!r} max_loops={max_loops} on {len(refs)} target(s)"
