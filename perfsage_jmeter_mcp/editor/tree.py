from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.editor.models import Selector

_TG_TAGS = frozenset(
    {
        "ThreadGroup",
        "kg.apc.jmeter.threads.SteppingThreadGroup",
        "kg.apc.jmeter.threads.UltimateThreadGroup",
        "SetupThreadGroup",
        "PostThreadGroup",
    }
)


@dataclass
class SamplerRef:
    """A targetable node: TransactionController preferred, else HTTPSamplerProxy."""

    element: ET.Element
    hash_tree: ET.Element
    parent_hash_tree: ET.Element
    index_in_parent: int
    name: str
    kind: str  # transaction | sampler


@dataclass
class LoadedPlan:
    root: ET.Element
    tree: ET.ElementTree
    tg: ET.Element
    tg_hash_tree: ET.Element
    tg_parent: ET.Element
    tg_index: int
    samplers: list[SamplerRef]


def _child_pairs(hash_tree: ET.Element) -> list[tuple[ET.Element, ET.Element]]:
    children = list(hash_tree)
    pairs: list[tuple[ET.Element, ET.Element]] = []
    i = 0
    while i < len(children):
        el = children[i]
        if el.tag == "hashTree":
            i += 1
            continue
        if i + 1 < len(children) and children[i + 1].tag == "hashTree":
            pairs.append((el, children[i + 1]))
            i += 2
        else:
            # orphan element without hashTree — synthesize empty
            empty = ET.Element("hashTree")
            pairs.append((el, empty))
            i += 1
    return pairs


def find_thread_groups(root: ET.Element) -> list[tuple[ET.Element, ET.Element, ET.Element, int]]:
    """Return (tg, tg_hash_tree, parent_hash_tree, index) for each thread group."""
    found: list[tuple[ET.Element, ET.Element, ET.Element, int]] = []

    def walk(parent: ET.Element) -> None:
        pairs = _child_pairs(parent)
        for el, ht in pairs:
            el_index = list(parent).index(el)
            if el.tag in _TG_TAGS or el.tag.endswith("ThreadGroup"):
                found.append((el, ht, parent, el_index))
            walk(ht)

    top = root.find("hashTree")
    if top is None:
        return found
    # TestPlan's hashTree
    for _plan, plan_ht in _child_pairs(top):
        walk(plan_ht)
    return found


def index_samplers(tg_hash_tree: ET.Element) -> list[SamplerRef]:
    """Index request targets: TransactionControllers, else bare HTTPSamplerProxies.

    Nested samplers under a TransactionController are not separate targets.
    """
    refs: list[SamplerRef] = []

    def walk(parent: ET.Element, *, under_transaction: bool = False) -> None:
        for el, ht in _child_pairs(parent):
            el_index = list(parent).index(el)
            name = el.get("testname") or ""
            if el.tag == "TransactionController":
                refs.append(
                    SamplerRef(
                        element=el,
                        hash_tree=ht,
                        parent_hash_tree=parent,
                        index_in_parent=el_index,
                        name=name,
                        kind="transaction",
                    )
                )
                walk(ht, under_transaction=True)
            elif el.tag == "HTTPSamplerProxy" and not under_transaction:
                refs.append(
                    SamplerRef(
                        element=el,
                        hash_tree=ht,
                        parent_hash_tree=parent,
                        index_in_parent=el_index,
                        name=name,
                        kind="sampler",
                    )
                )
                walk(ht, under_transaction=under_transaction)
            else:
                walk(ht, under_transaction=under_transaction)

    walk(tg_hash_tree)
    return refs


def resolve_targets(
    samplers: list[SamplerRef],
    selector: Selector | None,
    *,
    match_all: bool = False,
    from_method: str | None = None,
    root: ET.Element | None = None,
) -> list[SamplerRef]:
    if selector is None and match_all:
        targets = list(samplers)
    elif selector is None:
        raise errors.ScriptGenerationError(
            attempted="resolve edit selector",
            failure="selector is required",
            values={},
        )
    else:
        targets = []
        if selector.index is not None:
            if selector.index < 0 or selector.index >= len(samplers):
                raise errors.ScriptGenerationError(
                    attempted="resolve edit selector",
                    failure="sampler index out of range",
                    values={"index": selector.index, "count": len(samplers)},
                )
            targets = [samplers[selector.index]]
        elif selector.name is not None:
            targets = [ref for ref in samplers if ref.name == selector.name]
        else:
            assert selector.name_regex is not None
            pattern = re.compile(selector.name_regex)
            targets = [ref for ref in samplers if pattern.search(ref.name)]

        if not targets:
            raise errors.ScriptGenerationError(
                attempted="resolve edit selector",
                failure="no samplers matched selector",
                values={
                    "name": selector.name,
                    "index": selector.index,
                    "name_regex": selector.name_regex,
                    "candidates": ",".join(ref.name for ref in samplers[:20]),
                },
            )
        if len(targets) > 1 and selector.match != "all" and not match_all:
            raise errors.ScriptGenerationError(
                attempted="resolve edit selector",
                failure="ambiguous selector matches multiple samplers (use match=all)",
                values={
                    "count": len(targets),
                    "matches": ",".join(ref.name for ref in targets[:10]),
                },
            )
        if selector.match == "first" and not match_all:
            targets = targets[:1]

    if from_method is not None and root is not None:
        filtered: list[SamplerRef] = []
        for ref in targets:
            for sampler in ref.hash_tree.findall("HTTPSamplerProxy"):
                method_el = sampler.find("./stringProp[@name='HTTPSampler.method']")
                if method_el is not None and (method_el.text or "").upper() == from_method.upper():
                    filtered.append(ref)
                    break
            if ref.kind == "sampler":
                method_el = ref.element.find("./stringProp[@name='HTTPSampler.method']")
                if (
                    method_el is not None
                    and (method_el.text or "").upper() == from_method.upper()
                    and ref not in filtered
                ):
                    filtered.append(ref)
        targets = filtered
        if not targets:
            raise errors.ScriptGenerationError(
                attempted="resolve edit selector",
                failure="no samplers matched from_method filter",
                values={"from_method": from_method},
            )
    return targets


def replace_element(parent: ET.Element, old: ET.Element, new: ET.Element) -> None:
    index = list(parent).index(old)
    parent.remove(old)
    parent.insert(index, new)


def wrap_pair(
    parent: ET.Element,
    target: ET.Element,
    target_tree: ET.Element,
    wrapper: ET.Element,
) -> ET.Element:
    """Wrap target+hashTree inside wrapper+new_hashTree in the same parent."""
    children = list(parent)
    try:
        idx = children.index(target)
    except ValueError as exc:
        raise errors.ScriptGenerationError(
            attempted="wrap jmx node",
            failure="target element not found in parent hashTree",
            values={"tag": target.tag, "name": target.get("testname")},
        ) from exc
    # Expect hashTree immediately after
    if idx + 1 >= len(children) or children[idx + 1] is not target_tree:
        # re-find following hashTree
        if idx + 1 < len(children) and children[idx + 1].tag == "hashTree":
            target_tree = children[idx + 1]
        else:
            raise errors.ScriptGenerationError(
                attempted="wrap jmx node",
                failure="target missing sibling hashTree",
                values={"tag": target.tag},
            )
    parent.remove(target)
    parent.remove(target_tree)
    insert_at = idx
    parent.insert(insert_at, wrapper)
    new_tree = ET.Element("hashTree")
    new_tree.append(target)
    new_tree.append(target_tree)
    parent.insert(insert_at + 1, new_tree)
    return new_tree


def insert_before(
    parent: ET.Element,
    target: ET.Element,
    element: ET.Element,
) -> None:
    idx = list(parent).index(target)
    parent.insert(idx, element)
    parent.insert(idx + 1, ET.Element("hashTree"))


def insert_after_pair(
    parent: ET.Element,
    target: ET.Element,
    target_tree: ET.Element,
    element: ET.Element,
) -> None:
    idx = list(parent).index(target_tree)
    parent.insert(idx + 1, element)
    parent.insert(idx + 2, ET.Element("hashTree"))


def append_child(hash_tree: ET.Element, element: ET.Element) -> None:
    hash_tree.append(element)
    hash_tree.append(ET.Element("hashTree"))
