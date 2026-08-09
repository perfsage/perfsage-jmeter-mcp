from __future__ import annotations

from typing import Any

from perfsage_jmeter_mcp.editor.tree import (
    LoadedPlan,
    append_child,
    insert_after_pair,
    insert_before,
    resolve_targets,
)
from perfsage_jmeter_mcp.generator import elements


def apply_add_jsr223(plan: LoadedPlan, op: dict[str, Any]) -> str:
    script = str(op["script"])
    language = str(op.get("language", "groovy"))
    placement = str(op.get("placement", "before"))
    refs = resolve_targets(
        plan.samplers,
        op["_selector"],
        match_all=op["_selector"].match == "all",
    )
    for ref in refs:
        if placement == "before":
            el = elements.jsr223_preprocessor(script, language=language)
            insert_before(ref.parent_hash_tree, ref.element, el)
        elif placement == "after":
            el = elements.jsr223_postprocessor(script, language=language)
            insert_after_pair(ref.parent_hash_tree, ref.element, ref.hash_tree, el)
        else:
            el = elements.jsr223_preprocessor(script, language=language)
            append_child(ref.hash_tree, el)
    return f"add_jsr223 language={language} placement={placement} on {len(refs)} target(s)"
