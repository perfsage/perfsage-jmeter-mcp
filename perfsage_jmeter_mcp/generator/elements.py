from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from urllib.parse import parse_qsl, urlsplit

from perfsage_jmeter_mcp.correlator.engine import Extractor
from perfsage_jmeter_mcp.generator.workload import WorkloadProfile
from perfsage_jmeter_mcp.recorder.models import CapturedRequest


def _elem(
    tag: str,
    *,
    guiclass: str,
    testclass: str,
    testname: str,
) -> ET.Element:
    return ET.Element(
        tag,
        {
            "guiclass": guiclass,
            "testclass": testclass,
            "testname": testname,
            "enabled": "true",
        },
    )


def _string_prop(parent: ET.Element, name: str, value: str) -> None:
    prop = ET.SubElement(parent, "stringProp", {"name": name})
    prop.text = value


def _bool_prop(parent: ET.Element, name: str, value: bool) -> None:
    prop = ET.SubElement(parent, "boolProp", {"name": name})
    prop.text = "true" if value else "false"


def _int_prop(parent: ET.Element, name: str, value: int) -> None:
    prop = ET.SubElement(parent, "intProp", {"name": name})
    prop.text = str(value)


def _java_string_hash(value: str) -> int:
    h = 0
    for ch in value:
        h = (31 * h + ord(ch)) & 0xFFFFFFFF
    if h >= 0x80000000:
        h -= 0x100000000
    return h


def _loop_controller(loops: int) -> ET.Element:
    controller = ET.Element(
        "elementProp",
        {
            "name": "ThreadGroup.main_controller",
            "elementType": "LoopController",
            "guiclass": "LoopControlPanel",
            "testclass": "LoopController",
            "testname": "Loop Controller",
            "enabled": "true",
        },
    )
    _bool_prop(controller, "LoopController.continue_forever", False)
    if loops < 0:
        _int_prop(controller, "LoopController.loops", loops)
    else:
        _string_prop(controller, "LoopController.loops", str(loops))
    return controller


def _http_arguments(
    *,
    query: Mapping[str, str] | None = None,
    raw_body: str | None = None,
) -> ET.Element:
    args = ET.Element(
        "elementProp",
        {
            "name": "HTTPsampler.Arguments",
            "elementType": "Arguments",
            "guiclass": "HTTPArgumentsPanel",
            "testclass": "Arguments",
            "enabled": "true",
        },
    )
    collection = ET.SubElement(args, "collectionProp", {"name": "Arguments.arguments"})
    if raw_body is not None:
        arg = ET.SubElement(
            collection,
            "elementProp",
            {"name": "", "elementType": "HTTPArgument"},
        )
        _bool_prop(arg, "HTTPArgument.always_encode", False)
        _string_prop(arg, "Argument.value", raw_body)
        _string_prop(arg, "Argument.metadata", "=")
    if query:
        for name, value in query.items():
            arg = ET.SubElement(
                collection,
                "elementProp",
                {"name": name, "elementType": "HTTPArgument"},
            )
            _bool_prop(arg, "HTTPArgument.always_encode", False)
            _string_prop(arg, "Argument.name", name)
            _string_prop(arg, "Argument.value", value)
            _string_prop(arg, "Argument.metadata", "=")
            _bool_prop(arg, "HTTPArgument.use_equals", True)
    return args


def test_plan(name: str) -> ET.Element:
    el = _elem(
        "TestPlan",
        guiclass="TestPlanGui",
        testclass="TestPlan",
        testname=name,
    )
    _string_prop(el, "TestPlan.comments", "")
    _bool_prop(el, "TestPlan.functional_mode", False)
    _bool_prop(el, "TestPlan.tearDown_on_shutdown", True)
    _bool_prop(el, "TestPlan.serialize_threadgroups", False)
    udv = ET.SubElement(
        el,
        "elementProp",
        {
            "name": "TestPlan.user_defined_variables",
            "elementType": "Arguments",
            "guiclass": "ArgumentsPanel",
            "testclass": "Arguments",
            "testname": "User Defined Variables",
            "enabled": "true",
        },
    )
    ET.SubElement(udv, "collectionProp", {"name": "Arguments.arguments"})
    _string_prop(el, "TestPlan.user_define_classpath", "")
    return el


def thread_group(profile: WorkloadProfile) -> ET.Element:
    if profile.strategy == "stress":
        return _stepping_thread_group(profile)
    if profile.strategy == "burst":
        return _ultimate_thread_group(profile)

    el = _elem(
        "ThreadGroup",
        guiclass="ThreadGroupGui",
        testclass="ThreadGroup",
        testname="Thread Group",
    )
    _string_prop(el, "ThreadGroup.on_sample_error", "continue")
    el.append(_loop_controller(profile.loops))
    _string_prop(
        el,
        "ThreadGroup.num_threads",
        f"${{__P(perfsage.threads,{profile.threads})}}",
    )
    _string_prop(el, "ThreadGroup.ramp_time", str(profile.ramp_up_seconds))
    _bool_prop(el, "ThreadGroup.scheduler", True)
    _string_prop(
        el,
        "ThreadGroup.duration",
        f"${{__P(perfsage.duration,{profile.duration_seconds})}}",
    )
    _string_prop(el, "ThreadGroup.delay", "")
    _bool_prop(el, "ThreadGroup.same_user_on_next_iteration", True)
    return el


def _stepping_thread_group(profile: WorkloadProfile) -> ET.Element:
    step = max(1, profile.threads // 10)
    el = _elem(
        "kg.apc.jmeter.threads.SteppingThreadGroup",
        guiclass="kg.apc.jmeter.threads.SteppingThreadGroupGui",
        testclass="kg.apc.jmeter.threads.SteppingThreadGroup",
        testname="jp@gc - Stepping Thread Group",
    )
    _string_prop(el, "ThreadGroup.on_sample_error", "continue")
    _string_prop(
        el,
        "ThreadGroup.num_threads",
        f"${{__P(perfsage.threads,{profile.threads})}}",
    )
    _string_prop(el, "Threads initial delay", "0")
    _string_prop(el, "Start users count", str(step))
    _string_prop(el, "Start users count burst", "0")
    _string_prop(el, "Start users period", str(profile.ramp_up_seconds))
    _string_prop(el, "Stop users count", str(step))
    _string_prop(el, "Stop users period", "1")
    _string_prop(
        el,
        "flighttime",
        f"${{__P(perfsage.duration,{profile.duration_seconds})}}",
    )
    _string_prop(el, "rampUp", "0")
    el.append(_loop_controller(-1))
    return el


def _ultimate_schedule_row(
    parent: ET.Element,
    *,
    start_threads: int,
    initial_delay: int,
    startup_time: int,
    hold_load: int,
    shutdown_time: int,
) -> None:
    row_name = str(_java_string_hash(str(start_threads)))
    row = ET.SubElement(parent, "collectionProp", {"name": row_name})
    for value in (
        start_threads,
        initial_delay,
        startup_time,
        hold_load,
        shutdown_time,
    ):
        prop_name = str(_java_string_hash(str(value)))
        prop = ET.SubElement(row, "stringProp", {"name": prop_name})
        prop.text = str(value)


def _ultimate_thread_group(profile: WorkloadProfile) -> ET.Element:
    burst_threads = int(profile.burst_threads or 0)
    burst_duration = int(profile.burst_duration_seconds or 0)
    burst_start = int(profile.burst_start_seconds or 0)
    extra = burst_threads - profile.threads
    el = _elem(
        "kg.apc.jmeter.threads.UltimateThreadGroup",
        guiclass="kg.apc.jmeter.threads.UltimateThreadGroupGui",
        testclass="kg.apc.jmeter.threads.UltimateThreadGroup",
        testname="jp@gc - Ultimate Thread Group",
    )
    _string_prop(el, "ThreadGroup.on_sample_error", "continue")
    schedule = ET.SubElement(el, "collectionProp", {"name": "ultimatethreadgroupdata"})
    _ultimate_schedule_row(
        schedule,
        start_threads=profile.threads,
        initial_delay=0,
        startup_time=0,
        hold_load=profile.duration_seconds,
        shutdown_time=0,
    )
    if extra > 0:
        _ultimate_schedule_row(
            schedule,
            start_threads=extra,
            initial_delay=burst_start,
            startup_time=0,
            hold_load=burst_duration,
            shutdown_time=0,
        )
    _string_prop(el, "threads_schedule", "")
    el.append(_loop_controller(-1))
    return el


def http_defaults(scheme: str, host: str, port: int) -> ET.Element:
    el = _elem(
        "ConfigTestElement",
        guiclass="HttpDefaultsGui",
        testclass="ConfigTestElement",
        testname="HTTP Request Defaults",
    )
    el.append(_http_arguments())
    _string_prop(el, "HTTPSampler.domain", host)
    _string_prop(el, "HTTPSampler.port", str(port))
    _string_prop(el, "HTTPSampler.protocol", scheme)
    _string_prop(el, "HTTPSampler.contentEncoding", "")
    _string_prop(el, "HTTPSampler.path", "")
    return el


def header_manager(headers: Mapping[str, str]) -> ET.Element:
    el = _elem(
        "HeaderManager",
        guiclass="HeaderPanel",
        testclass="HeaderManager",
        testname="HTTP Header Manager",
    )
    collection = ET.SubElement(el, "collectionProp", {"name": "HeaderManager.headers"})
    for name, value in headers.items():
        item = ET.SubElement(collection, "elementProp", {"name": "", "elementType": "Header"})
        _string_prop(item, "Header.name", name)
        _string_prop(item, "Header.value", value)
    return el


def cookie_manager() -> ET.Element:
    el = _elem(
        "CookieManager",
        guiclass="CookiePanel",
        testclass="CookieManager",
        testname="HTTP Cookie Manager",
    )
    ET.SubElement(el, "collectionProp", {"name": "CookieManager.cookies"})
    _bool_prop(el, "CookieManager.clearEachIteration", False)
    _bool_prop(el, "CookieManager.controlledByThreadGroup", False)
    return el


def cache_manager() -> ET.Element:
    el = _elem(
        "CacheManager",
        guiclass="CacheManagerGui",
        testclass="CacheManager",
        testname="HTTP Cache Manager",
    )
    _bool_prop(el, "clearEachIteration", False)
    _bool_prop(el, "useExpires", True)
    _bool_prop(el, "CacheManager.controlledByThread", False)
    return el


def request_query(request: CapturedRequest) -> dict[str, str]:
    """Query arguments as the sampler sends them: raw, never re-encoded."""
    query = dict(request.query)
    if not query:
        query = {
            name: value
            for name, value in parse_qsl(urlsplit(request.url).query, keep_blank_values=True)
        }
    return query


def http_sampler(request: CapturedRequest) -> ET.Element:
    el = _elem(
        "HTTPSamplerProxy",
        guiclass="HttpTestSampleGui",
        testclass="HTTPSamplerProxy",
        testname=request.name,
    )
    query = request_query(request)
    # postBodyRaw concatenates ALL Argument values into the entity body, so
    # named query args must live on the path — not as Argument siblings.
    if request.body is not None:
        _bool_prop(el, "HTTPSampler.postBodyRaw", True)
        el.append(_http_arguments(raw_body=request.body))
        path = request.path
        if query:
            qs = "&".join(f"{name}={value}" for name, value in query.items())
            path = f"{path}?{qs}"
    else:
        el.append(_http_arguments(query=query))
        path = request.path
    _string_prop(el, "HTTPSampler.domain", request.host)
    _string_prop(el, "HTTPSampler.port", str(request.port))
    _string_prop(el, "HTTPSampler.protocol", request.scheme)
    _string_prop(el, "HTTPSampler.contentEncoding", "")
    _string_prop(el, "HTTPSampler.path", path)
    _string_prop(el, "HTTPSampler.method", request.method)
    _bool_prop(el, "HTTPSampler.follow_redirects", True)
    _bool_prop(el, "HTTPSampler.auto_redirects", False)
    _bool_prop(el, "HTTPSampler.use_keepalive", True)
    _bool_prop(el, "HTTPSampler.DO_MULTIPART_POST", False)
    _string_prop(el, "HTTPSampler.embedded_url_re", "")
    _string_prop(el, "HTTPSampler.connect_timeout", "")
    _string_prop(el, "HTTPSampler.response_timeout", "")
    return el


def transaction_controller(name: str) -> ET.Element:
    el = _elem(
        "TransactionController",
        guiclass="TransactionControllerGui",
        testclass="TransactionController",
        testname=name,
    )
    _bool_prop(el, "TransactionController.includeTimers", False)
    _bool_prop(el, "TransactionController.parent", False)
    return el


def json_extractor(extractor: Extractor) -> ET.Element:
    el = _elem(
        "JSONPostProcessor",
        guiclass="JSONPostProcessorGui",
        testclass="JSONPostProcessor",
        testname=f"JSON Extractor - {extractor.variable}",
    )
    _string_prop(el, "JSONPostProcessor.referenceNames", extractor.variable)
    _string_prop(el, "JSONPostProcessor.jsonPathExprs", extractor.expression)
    _string_prop(el, "JSONPostProcessor.match_numbers", str(extractor.match_number))
    _string_prop(el, "JSONPostProcessor.defaultValues", extractor.default_value)
    return el


def regex_extractor(extractor: Extractor) -> ET.Element:
    el = _elem(
        "RegexExtractor",
        guiclass="RegexExtractorGui",
        testclass="RegexExtractor",
        testname=f"Regular Expression Extractor - {extractor.variable}",
    )
    use_headers = "true" if extractor.scope == "headers" else "false"
    _string_prop(el, "RegexExtractor.useHeaders", use_headers)
    _string_prop(el, "RegexExtractor.refname", extractor.variable)
    _string_prop(el, "RegexExtractor.regex", extractor.expression)
    _string_prop(el, "RegexExtractor.template", "$1$")
    _string_prop(el, "RegexExtractor.default", extractor.default_value)
    _string_prop(el, "RegexExtractor.match_number", str(extractor.match_number))
    return el


def boundary_extractor(extractor: Extractor) -> ET.Element:
    el = _elem(
        "BoundaryExtractor",
        guiclass="BoundaryExtractorGui",
        testclass="BoundaryExtractor",
        testname=f"Boundary Extractor - {extractor.variable}",
    )
    use_headers = "true" if extractor.scope == "headers" else "false"
    _string_prop(el, "BoundaryExtractor.useHeaders", use_headers)
    _string_prop(el, "BoundaryExtractor.refname", extractor.variable)
    _string_prop(el, "BoundaryExtractor.lboundary", extractor.left_boundary)
    _string_prop(el, "BoundaryExtractor.rboundary", extractor.right_boundary)
    _string_prop(el, "BoundaryExtractor.default", extractor.default_value)
    _string_prop(el, "BoundaryExtractor.match_number", str(extractor.match_number))
    return el


def response_assertion(codes: Sequence[int | str]) -> ET.Element:
    el = _elem(
        "ResponseAssertion",
        guiclass="AssertionGui",
        testclass="ResponseAssertion",
        testname="Response Assertion",
    )
    collection = ET.SubElement(el, "collectionProp", {"name": "Asserion.test_strings"})
    for code in codes:
        text = str(code)
        prop = ET.SubElement(
            collection,
            "stringProp",
            {"name": str(_java_string_hash(text))},
        )
        prop.text = text
    _string_prop(el, "Assertion.custom_message", "")
    _string_prop(el, "Assertion.test_field", "Assertion.response_code")
    _bool_prop(el, "Assertion.assume_success", False)
    _int_prop(el, "Assertion.test_type", 8)
    return el


def loop_controller(loops: int, *, name: str = "Loop Controller") -> ET.Element:
    el = _elem(
        "LoopController",
        guiclass="LoopControlPanel",
        testclass="LoopController",
        testname=name,
    )
    _bool_prop(el, "LoopController.continue_forever", False)
    if loops < 0:
        _int_prop(el, "LoopController.loops", loops)
    else:
        _string_prop(el, "LoopController.loops", str(loops))
    return el


def while_controller(condition: str, *, name: str = "While Controller") -> ET.Element:
    el = _elem(
        "WhileController",
        guiclass="WhileControllerGui",
        testclass="WhileController",
        testname=name,
    )
    _string_prop(el, "WhileController.condition", condition)
    return el


def jsr223_preprocessor(
    script: str,
    *,
    language: str = "groovy",
    name: str = "JSR223 PreProcessor",
) -> ET.Element:
    el = _elem(
        "JSR223PreProcessor",
        guiclass="TestBeanGUI",
        testclass="JSR223PreProcessor",
        testname=name,
    )
    _string_prop(el, "scriptLanguage", language)
    _string_prop(el, "parameters", "")
    _string_prop(el, "filename", "")
    _string_prop(el, "cacheKey", "true")
    _string_prop(el, "script", script)
    return el


def jsr223_postprocessor(
    script: str,
    *,
    language: str = "groovy",
    name: str = "JSR223 PostProcessor",
) -> ET.Element:
    el = _elem(
        "JSR223PostProcessor",
        guiclass="TestBeanGUI",
        testclass="JSR223PostProcessor",
        testname=name,
    )
    _string_prop(el, "scriptLanguage", language)
    _string_prop(el, "parameters", "")
    _string_prop(el, "filename", "")
    _string_prop(el, "cacheKey", "true")
    _string_prop(el, "script", script)
    return el


def constant_timer(ms: int) -> ET.Element:
    el = _elem(
        "ConstantTimer",
        guiclass="ConstantTimerGui",
        testclass="ConstantTimer",
        testname="Constant Timer",
    )
    _string_prop(el, "ConstantTimer.delay", str(ms))
    return el


def csv_data_set(filename: str, variable_names: Sequence[str]) -> ET.Element:
    el = _elem(
        "CSVDataSet",
        guiclass="TestBeanGUI",
        testclass="CSVDataSet",
        testname="CSV Data Set Config",
    )
    _string_prop(el, "filename", filename)
    _string_prop(el, "fileEncoding", "")
    _string_prop(el, "variableNames", ",".join(variable_names))
    _bool_prop(el, "ignoreFirstLine", False)
    _string_prop(el, "delimiter", ",")
    _bool_prop(el, "quotedData", False)
    _bool_prop(el, "recycle", True)
    _bool_prop(el, "stopThread", False)
    _string_prop(el, "shareMode", "shareMode.all")
    return el


def user_defined_variables(mapping: Mapping[str, str]) -> ET.Element:
    el = _elem(
        "Arguments",
        guiclass="ArgumentsPanel",
        testclass="Arguments",
        testname="User Defined Variables",
    )
    collection = ET.SubElement(el, "collectionProp", {"name": "Arguments.arguments"})
    for name, value in mapping.items():
        arg = ET.SubElement(
            collection,
            "elementProp",
            {"name": name, "elementType": "Argument"},
        )
        _string_prop(arg, "Argument.name", name)
        _string_prop(arg, "Argument.value", value)
        _string_prop(arg, "Argument.metadata", "=")
    return el


def backend_listener(implementation: str, properties: Mapping[str, str]) -> ET.Element:
    el = _elem(
        "BackendListener",
        guiclass="BackendListenerGui",
        testclass="BackendListener",
        testname="Backend Listener",
    )
    args = ET.SubElement(
        el,
        "elementProp",
        {
            "name": "arguments",
            "elementType": "Arguments",
            "guiclass": "ArgumentsPanel",
            "testclass": "Arguments",
            "enabled": "true",
        },
    )
    collection = ET.SubElement(args, "collectionProp", {"name": "Arguments.arguments"})
    for name, value in properties.items():
        arg = ET.SubElement(
            collection,
            "elementProp",
            {"name": name, "elementType": "Argument"},
        )
        _string_prop(arg, "Argument.name", name)
        _string_prop(arg, "Argument.value", value)
        _string_prop(arg, "Argument.metadata", "=")
    _string_prop(el, "classname", implementation)
    return el


def simple_data_writer(filename: str) -> ET.Element:
    el = _elem(
        "ResultCollector",
        guiclass="SimpleDataWriter",
        testclass="ResultCollector",
        testname="Simple Data Writer",
    )
    _bool_prop(el, "ResultCollector.error_logging", False)
    obj = ET.SubElement(el, "objProp")
    name_el = ET.SubElement(obj, "name")
    name_el.text = "saveConfig"
    value = ET.SubElement(obj, "value", {"class": "SampleSaveConfiguration"})
    for tag, text in (
        ("time", "true"),
        ("latency", "true"),
        ("timestamp", "true"),
        ("success", "true"),
        ("label", "true"),
        ("code", "true"),
        ("message", "true"),
        ("threadName", "true"),
        ("dataType", "true"),
        ("encoding", "false"),
        ("assertions", "true"),
        ("subresults", "true"),
        ("responseData", "false"),
        ("samplerData", "false"),
        ("xml", "false"),
        ("fieldNames", "true"),
        ("responseHeaders", "false"),
        ("requestHeaders", "false"),
        ("responseDataOnError", "false"),
        ("saveAssertionResultsFailureMessage", "true"),
        ("assertionsResultsToSave", "0"),
        ("bytes", "true"),
        ("sentBytes", "true"),
        ("url", "true"),
        ("threadCounts", "true"),
        ("idleTime", "true"),
        ("connectTime", "true"),
    ):
        child = ET.SubElement(value, tag)
        child.text = text
    _string_prop(el, "filename", filename)
    return el
