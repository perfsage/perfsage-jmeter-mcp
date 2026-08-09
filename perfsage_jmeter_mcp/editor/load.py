from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.editor.tree import LoadedPlan, find_thread_groups, index_samplers


def load_plan(plan_path: Path) -> LoadedPlan:
    if not plan_path.is_file():
        raise errors.ScriptGenerationError(
            attempted="load jmx for edit",
            failure="plan file not found",
            values={"plan_path": str(plan_path)},
        )
    try:
        tree = ET.parse(plan_path)
    except ET.ParseError as exc:
        raise errors.ScriptGenerationError(
            attempted="load jmx for edit",
            failure="invalid JMX XML",
            values={"plan_path": str(plan_path), "error": str(exc)},
        ) from exc
    root = tree.getroot()
    if root.tag != "jmeterTestPlan":
        raise errors.ScriptGenerationError(
            attempted="load jmx for edit",
            failure="root element must be jmeterTestPlan",
            values={"tag": root.tag},
        )
    groups = find_thread_groups(root)
    if len(groups) == 0:
        raise errors.ScriptGenerationError(
            attempted="load jmx for edit",
            failure="no ThreadGroup found",
            values={"plan_path": str(plan_path)},
        )
    if len(groups) > 1:
        raise errors.ScriptGenerationError(
            attempted="load jmx for edit",
            failure="multiple ThreadGroups are not supported",
            values={"count": len(groups), "plan_path": str(plan_path)},
        )
    tg, tg_ht, parent, tg_index = groups[0]
    samplers = index_samplers(tg_ht)
    return LoadedPlan(
        root=root,
        tree=tree,
        tg=tg,
        tg_hash_tree=tg_ht,
        tg_parent=parent,
        tg_index=tg_index,
        samplers=samplers,
    )
