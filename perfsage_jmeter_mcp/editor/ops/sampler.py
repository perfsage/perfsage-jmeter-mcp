from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any

from perfsage_jmeter_mcp.editor.models import Selector
from perfsage_jmeter_mcp.editor.tree import LoadedPlan, SamplerRef, resolve_targets
from perfsage_jmeter_mcp.generator.elements import _bool_prop, _http_arguments, _string_prop


def _http_samplers(ref: SamplerRef) -> list[ET.Element]:
    if ref.kind == "sampler":
        return [ref.element]
    return list(ref.hash_tree.findall("HTTPSamplerProxy"))


def _set_prop(parent: ET.Element, name: str, value: str) -> None:
    prop = parent.find(f"./stringProp[@name='{name}']")
    if prop is None:
        _string_prop(parent, name, value)
    else:
        prop.text = value


def _targets(plan: LoadedPlan, op: dict[str, Any]) -> list[SamplerRef]:
    selector: Selector | None = op.get("_selector")
    match_all = op.get("match") == "all" or (
        selector is not None and selector.match == "all"
    )
    return resolve_targets(
        plan.samplers,
        selector,
        match_all=match_all and selector is None,
        from_method=op.get("from_method"),
        root=plan.root,
    )


def apply_change_method(plan: LoadedPlan, op: dict[str, Any]) -> str:
    method = str(op["method"]).upper()
    from_method = op.get("from_method")
    selector: Selector | None = op.get("_selector")
    match_all = op.get("match") == "all"
    if selector is None and match_all:
        refs = list(plan.samplers)
    else:
        refs = resolve_targets(
            plan.samplers,
            selector,
            match_all=bool(selector and selector.match == "all"),
        )
    changed = 0
    for ref in refs:
        for sampler in _http_samplers(ref):
            method_el = sampler.find("./stringProp[@name='HTTPSampler.method']")
            old = (method_el.text or "") if method_el is not None else ""
            if from_method and old.upper() != str(from_method).upper():
                continue
            _set_prop(sampler, "HTTPSampler.method", method)
            name = sampler.get("testname") or ""
            if old and name.startswith(f"{old} "):
                sampler.set("testname", f"{method}{name[len(old):]}")
            if ref.kind == "transaction" and old and ref.name.startswith(f"{old} "):
                new_name = f"{method}{ref.name[len(old):]}"
                ref.element.set("testname", new_name)
                ref.name = new_name
            changed += 1
    return f"change_method → {method} ({changed} sampler(s))"


def apply_set_path(plan: LoadedPlan, op: dict[str, Any]) -> str:
    path = str(op["path"])
    refs = _targets(plan, op)
    for ref in refs:
        for sampler in _http_samplers(ref):
            _set_prop(sampler, "HTTPSampler.path", path)
    return f"set_path {path!r} on {len(refs)} target(s)"


def apply_set_header(plan: LoadedPlan, op: dict[str, Any]) -> str:
    header = str(op["header"])
    value = str(op["value"])
    refs = _targets(plan, op)
    for ref in refs:
        # HeaderManager under transaction hashTree
        managers = list(ref.hash_tree.findall("HeaderManager"))
        if not managers and ref.kind == "sampler":
            managers = list(ref.parent_hash_tree.findall("HeaderManager"))
        if not managers:
            from perfsage_jmeter_mcp.generator import elements

            mgr = elements.header_manager({header: value})
            # insert before sampler inside transaction tree
            if ref.kind == "transaction":
                ref.hash_tree.insert(0, mgr)
                ref.hash_tree.insert(1, ET.Element("hashTree"))
            else:
                idx = list(ref.parent_hash_tree).index(ref.element)
                ref.parent_hash_tree.insert(idx, mgr)
                ref.parent_hash_tree.insert(idx + 1, ET.Element("hashTree"))
            continue
        mgr = managers[0]
        collection = mgr.find("./collectionProp[@name='HeaderManager.headers']")
        if collection is None:
            continue
        updated = False
        for item in collection.findall("elementProp"):
            name_el = item.find("./stringProp[@name='Header.name']")
            if name_el is not None and name_el.text == header:
                val_el = item.find("./stringProp[@name='Header.value']")
                if val_el is not None:
                    val_el.text = value
                updated = True
                break
        if not updated:
            item = ET.SubElement(
                collection, "elementProp", {"name": "", "elementType": "Header"}
            )
            _string_prop(item, "Header.name", header)
            _string_prop(item, "Header.value", value)
    return f"set_header {header} on {len(refs)} target(s)"


def apply_set_body(plan: LoadedPlan, op: dict[str, Any]) -> str:
    body = str(op["body"])
    refs = _targets(plan, op)
    for ref in refs:
        for sampler in _http_samplers(ref):
            post_raw = sampler.find("./boolProp[@name='HTTPSampler.postBodyRaw']")
            if post_raw is None:
                _bool_prop(sampler, "HTTPSampler.postBodyRaw", True)
            else:
                post_raw.text = "true"
            # replace Arguments element
            args = sampler.find("./elementProp[@name='HTTPsampler.Arguments']")
            if args is not None:
                sampler.remove(args)
            # insert after postBodyRaw if present
            new_args = _http_arguments(raw_body=body)
            insert_at = 0
            for i, child in enumerate(list(sampler)):
                if child.tag == "boolProp" and child.get("name") == "HTTPSampler.postBodyRaw":
                    insert_at = i + 1
                    break
            sampler.insert(insert_at, new_args)
    return f"set_body on {len(refs)} target(s)"


def apply_rename_sampler(plan: LoadedPlan, op: dict[str, Any]) -> str:
    new_name = str(op["new_name"])
    refs = _targets(plan, op)
    for ref in refs:
        old = ref.name
        ref.element.set("testname", new_name)
        ref.name = new_name
        for sampler in _http_samplers(ref):
            if sampler is not ref.element:
                sampler.set("testname", new_name)
        _ = old
    return f"rename_sampler → {new_name!r} ({len(refs)} target(s))"
