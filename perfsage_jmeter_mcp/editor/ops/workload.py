from __future__ import annotations

from typing import Any

from perfsage_jmeter_mcp.editor.tree import LoadedPlan, replace_element
from perfsage_jmeter_mcp.generator import elements
from perfsage_jmeter_mcp.generator.workload import parse_workload


def apply_set_workload(plan: LoadedPlan, op: dict[str, Any]) -> str:
    profile = parse_workload(op["workload"])
    new_tg = elements.thread_group(profile)
    replace_element(plan.tg_parent, plan.tg, new_tg)
    plan.tg = new_tg
    return f"set_workload strategy={profile.strategy} threads={profile.threads}"
