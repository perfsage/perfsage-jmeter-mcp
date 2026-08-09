from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from perfsage_jmeter_mcp import errors

_OP_KEYS: dict[str, frozenset[str]] = {
    "set_workload": frozenset({"op", "workload"}),
    "change_method": frozenset(
        {"op", "method", "name", "index", "name_regex", "match", "from_method"}
    ),
    "set_path": frozenset({"op", "path", "name", "index", "name_regex", "match"}),
    "set_header": frozenset(
        {"op", "header", "value", "name", "index", "name_regex", "match"}
    ),
    "set_body": frozenset({"op", "body", "name", "index", "name_regex", "match"}),
    "rename_sampler": frozenset(
        {"op", "new_name", "name", "index", "name_regex", "match"}
    ),
    "wrap_loop": frozenset({"op", "loops", "name", "index", "name_regex", "match"}),
    "wrap_while": frozenset(
        {"op", "condition", "max_loops", "name", "index", "name_regex", "match"}
    ),
    "add_jsr223": frozenset(
        {
            "op",
            "script",
            "language",
            "placement",
            "name",
            "index",
            "name_regex",
            "match",
        }
    ),
}

_JSR223_MAX_BYTES = 32 * 1024


@dataclass(frozen=True)
class Selector:
    name: str | None = None
    index: int | None = None
    name_regex: str | None = None
    match: str = "first"

    def validate(self) -> None:
        present = sum(
            1 for value in (self.name, self.index, self.name_regex) if value is not None
        )
        if present != 1:
            raise errors.ScriptGenerationError(
                attempted="parse edit selector",
                failure="selector requires exactly one of name, index, name_regex",
                values={
                    "name": self.name,
                    "index": self.index,
                    "name_regex": self.name_regex,
                },
            )
        if self.match not in {"first", "all"}:
            raise errors.ScriptGenerationError(
                attempted="parse edit selector",
                failure="match must be first or all",
                values={"match": self.match},
            )
        if self.name_regex is not None:
            try:
                re.compile(self.name_regex)
            except re.error as exc:
                raise errors.ScriptGenerationError(
                    attempted="parse edit selector",
                    failure="invalid name_regex",
                    values={"name_regex": self.name_regex, "error": str(exc)},
                ) from exc


def _selector_from_payload(
    payload: dict[str, Any],
    *,
    allow_match_all_only: bool = False,
) -> Selector | None:
    has_sel = any(key in payload for key in ("name", "index", "name_regex"))
    if not has_sel:
        if allow_match_all_only and payload.get("match") == "all":
            return None
        return None
    index = payload.get("index")
    return Selector(
        name=None if payload.get("name") is None else str(payload["name"]),
        index=None if index is None else int(index),
        name_regex=(
            None if payload.get("name_regex") is None else str(payload["name_regex"])
        ),
        match=str(payload.get("match", "first")),
    )


def parse_operations(operations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not operations:
        raise errors.ScriptGenerationError(
            attempted="parse edit operations",
            failure="operations must be a non-empty list",
            values={"count": 0},
        )
    parsed: list[dict[str, Any]] = []
    for i, raw in enumerate(operations):
        if not isinstance(raw, dict):
            raise errors.ScriptGenerationError(
                attempted="parse edit operations",
                failure="operation must be an object",
                values={"index": i, "type": type(raw).__name__},
            )
        op = raw.get("op")
        if not isinstance(op, str) or op not in _OP_KEYS:
            raise errors.ScriptGenerationError(
                attempted="parse edit operations",
                failure="unknown or missing op",
                values={
                    "index": i,
                    "op": op,
                    "allowed": ",".join(sorted(_OP_KEYS)),
                },
            )
        unknown = sorted(set(raw) - _OP_KEYS[op])
        if unknown:
            raise errors.ScriptGenerationError(
                attempted="parse edit operations",
                failure="unknown keys",
                values={"op": op, "unknown": ",".join(unknown)},
            )
        item = dict(raw)
        if op == "add_jsr223":
            script = str(item.get("script", ""))
            if not script:
                raise errors.ScriptGenerationError(
                    attempted="parse edit operations",
                    failure="script is required",
                    values={"op": op},
                )
            if len(script.encode("utf-8")) > _JSR223_MAX_BYTES:
                raise errors.ScriptGenerationError(
                    attempted="parse edit operations",
                    failure="script exceeds 32 KiB limit",
                    values={"bytes": len(script.encode("utf-8"))},
                )
            lang = str(item.get("language", "groovy")).lower()
            if lang == "beanshell":
                lang = "beanshell"
            elif lang != "groovy":
                raise errors.ScriptGenerationError(
                    attempted="parse edit operations",
                    failure="language must be groovy or beanshell",
                    values={"language": lang},
                )
            item["language"] = lang
            placement = str(item.get("placement", "before"))
            if placement not in {"before", "after", "child"}:
                raise errors.ScriptGenerationError(
                    attempted="parse edit operations",
                    failure="placement must be before, after, or child",
                    values={"placement": placement},
                )
            item["placement"] = placement
        if op == "wrap_while":
            item.setdefault("max_loops", 100)
            if int(item["max_loops"]) <= 0:
                raise errors.ScriptGenerationError(
                    attempted="parse edit operations",
                    failure="max_loops must be positive",
                    values={"max_loops": item["max_loops"]},
                )
            if not item.get("condition"):
                raise errors.ScriptGenerationError(
                    attempted="parse edit operations",
                    failure="condition is required",
                    values={"op": op},
                )
        if op == "wrap_loop" and int(item.get("loops", 0)) == 0:
            raise errors.ScriptGenerationError(
                attempted="parse edit operations",
                failure="loops must be non-zero",
                values={"loops": item.get("loops")},
            )
        if op == "set_workload" and not isinstance(item.get("workload"), dict):
            raise errors.ScriptGenerationError(
                attempted="parse edit operations",
                failure="workload object is required",
                values={"op": op},
            )
        if op != "set_workload":
            allow_all = op == "change_method" and item.get("match") == "all"
            selector = _selector_from_payload(item, allow_match_all_only=allow_all)
            if selector is None and not allow_all:
                raise errors.ScriptGenerationError(
                    attempted="parse edit operations",
                    failure="selector required (name, index, or name_regex)",
                    values={"op": op},
                )
            if selector is not None:
                selector.validate()
                item["_selector"] = selector
            else:
                item["_selector"] = None
        parsed.append(item)
    return parsed
