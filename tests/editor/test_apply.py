from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.editor.apply import edit_jmx

FIXTURE = Path(__file__).parent / "fixtures" / "sample_plan.jmx"


def test_empty_operations_rejected(tmp_path: Path) -> None:
    with pytest.raises(errors.ScriptGenerationError, match="operations"):
        edit_jmx(FIXTURE, [], output_path=tmp_path / "out.jmx")


def test_writes_new_file_by_default(tmp_path: Path) -> None:
    out = tmp_path / "edited.jmx"
    result = edit_jmx(
        FIXTURE,
        [{"op": "change_method", "method": "PUT", "name": "GET /login"}],
        output_path=out,
    )

    assert result.path == out
    assert out.is_file()
    assert FIXTURE.read_text(encoding="utf-8") != out.read_text(encoding="utf-8")
    root = ET.parse(out).getroot()
    sampler = root.find(".//HTTPSamplerProxy[@testname='PUT /login']")
    assert sampler is not None
    method = sampler.find("./stringProp[@name='HTTPSampler.method']")
    assert method is not None and method.text == "PUT"


def test_overwrite_requires_flag(tmp_path: Path) -> None:
    plan = tmp_path / "plan.jmx"
    plan.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")

    with pytest.raises(errors.ScriptGenerationError, match="overwrite"):
        edit_jmx(
            plan,
            [{"op": "change_method", "method": "POST", "name": "GET /login"}],
            output_path=plan,
            overwrite=False,
        )


def test_overwrite_true_replaces_source(tmp_path: Path) -> None:
    plan = tmp_path / "plan.jmx"
    plan.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")

    result = edit_jmx(
        plan,
        [{"op": "change_method", "method": "POST", "name": "GET /login"}],
        output_path=plan,
        overwrite=True,
    )

    assert result.path == plan
    root = ET.parse(plan).getroot()
    method = root.find(
        ".//HTTPSamplerProxy[@testname='POST /login']/stringProp[@name='HTTPSampler.method']"
    )
    assert method is not None and method.text == "POST"


def test_multi_thread_group_rejected(tmp_path: Path) -> None:
    root = ET.parse(FIXTURE).getroot()
    top = root.find("hashTree")
    assert top is not None and len(list(top)) >= 2
    plan_ht = list(top)[1]
    assert plan_ht.tag == "hashTree"
    extra = ET.Element(
        "ThreadGroup",
        {
            "guiclass": "ThreadGroupGui",
            "testclass": "ThreadGroup",
            "testname": "Extra",
            "enabled": "true",
        },
    )
    plan_ht.append(extra)
    plan_ht.append(ET.Element("hashTree"))
    bad = tmp_path / "multi.jmx"
    bad.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode"),
        encoding="utf-8",
    )

    with pytest.raises(errors.ScriptGenerationError, match=r"[Tt]hread"):
        edit_jmx(
            bad,
            [{"op": "change_method", "method": "POST", "match": "all"}],
            output_path=tmp_path / "out.jmx",
        )


def test_set_workload_stress_preserves_samplers(tmp_path: Path) -> None:
    out = tmp_path / "stress.jmx"
    result = edit_jmx(
        FIXTURE,
        [
            {
                "op": "set_workload",
                "workload": {
                    "strategy": "stress",
                    "threads": 50,
                    "ramp_up_seconds": 10,
                    "duration_seconds": 300,
                },
            }
        ],
        output_path=out,
    )

    root = ET.parse(out).getroot()
    assert root.find(".//kg.apc.jmeter.threads.SteppingThreadGroup") is not None
    assert len(root.findall(".//HTTPSamplerProxy")) >= 1
    assert "stress" in result.summary.lower() or "Stepping" in result.summary


def test_set_workload_burst(tmp_path: Path) -> None:
    out = tmp_path / "burst.jmx"
    edit_jmx(
        FIXTURE,
        [
            {
                "op": "set_workload",
                "workload": {
                    "strategy": "burst",
                    "threads": 10,
                    "duration_seconds": 1200,
                    "burst_threads": 80,
                    "burst_duration_seconds": 300,
                    "burst_start_seconds": 600,
                },
            }
        ],
        output_path=out,
    )

    text = out.read_text(encoding="utf-8")
    assert "UltimateThreadGroup" in text


def test_change_method_all_gets(tmp_path: Path) -> None:
    out = tmp_path / "methods.jmx"
    edit_jmx(
        FIXTURE,
        [{"op": "change_method", "method": "POST", "match": "all", "from_method": "GET"}],
        output_path=out,
    )

    root = ET.parse(out).getroot()
    for sampler in root.findall(".//HTTPSamplerProxy"):
        method = sampler.find("./stringProp[@name='HTTPSampler.method']")
        assert method is not None
        # non-GET methods stay; GETs become POST
        name = sampler.get("testname", "")
        if name.startswith("GET "):
            assert method.text == "POST"


def test_wrap_loop(tmp_path: Path) -> None:
    out = tmp_path / "loop.jmx"
    edit_jmx(
        FIXTURE,
        [{"op": "wrap_loop", "loops": 10, "name": "POST /api/auth/login"}],
        output_path=out,
    )

    root = ET.parse(out).getroot()
    loop = root.find(".//LoopController[@testname]")
    assert loop is not None
    loops_prop = loop.find("./stringProp[@name='LoopController.loops']")
    assert loops_prop is not None and loops_prop.text == "10"
    assert root.find(".//HTTPSamplerProxy[@testname='POST /api/auth/login']") is not None


def test_wrap_while(tmp_path: Path) -> None:
    out = tmp_path / "while.jmx"
    edit_jmx(
        FIXTURE,
        [
            {
                "op": "wrap_while",
                "condition": "${cart_count}>0",
                "max_loops": 25,
                "name_regex": ".*checkout.*",
            }
        ],
        output_path=out,
    )

    root = ET.parse(out).getroot()
    while_el = root.find(".//WhileController")
    assert while_el is not None
    cond = while_el.find("./stringProp[@name='WhileController.condition']")
    assert cond is not None and cond.text == "${cart_count}>0"


def test_add_jsr223(tmp_path: Path) -> None:
    out = tmp_path / "script.jmx"
    edit_jmx(
        FIXTURE,
        [
            {
                "op": "add_jsr223",
                "script": "vars.put('x','1');",
                "language": "groovy",
                "placement": "before",
                "name": "GET /login",
            }
        ],
        output_path=out,
    )

    root = ET.parse(out).getroot()
    assert (
        root.find(".//JSR223Sampler") is not None
        or root.find(".//JSR223PreProcessor") is not None
    )


def test_selector_miss(tmp_path: Path) -> None:
    with pytest.raises(errors.ScriptGenerationError, match=r"no samplers matched"):
        edit_jmx(
            FIXTURE,
            [{"op": "change_method", "method": "DELETE", "name": "NO SUCH SAMPLER"}],
            output_path=tmp_path / "out.jmx",
        )


def test_unknown_op_rejected(tmp_path: Path) -> None:
    with pytest.raises(errors.ScriptGenerationError, match=r"unknown or missing op"):
        edit_jmx(
            FIXTURE,
            [{"op": "teleport_samplers"}],
            output_path=tmp_path / "out.jmx",
        )
