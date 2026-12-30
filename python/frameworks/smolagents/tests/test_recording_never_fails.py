"""A value that is hard to record must not turn a working call into an error."""

import datetime

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from smolagents import Tool
from traceai_smolagents import SmolagentsInstrumentor


class Table:
    """Like a pandas DataFrame: no truth value, and dates as keys in ``to_dict()``."""

    def __bool__(self):
        raise ValueError("The truth value of a Table is ambiguous")

    def to_dict(self):
        return {datetime.date(2030, 1, 2): {("a", 1): 3}}


class Array:
    """Like a numpy array: no truth value and no attributes of its own."""

    __slots__ = ()

    def __bool__(self):
        raise ValueError("The truth value of an array is ambiguous")

    def __repr__(self):
        return "Array(1, 2)"


class Hostile:
    __slots__ = ()

    def __bool__(self):
        raise RuntimeError("no truth value")

    def __str__(self):
        raise RuntimeError("no text")

    __repr__ = __str__


class Echo(Tool):
    name = "echo"
    description = "Returns its input."
    # Names that the instrumentation uses for its own parameters.
    inputs = {name: {"type": "any", "description": name, "nullable": True}
              for name in ("value", "args", "source", "method", "step")}
    output_type = "any"

    def forward(self, value=None, args=None, source=None, method=None, step=None):
        return value


@pytest.fixture
def exporter():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = SmolagentsInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    yield exporter
    instrumentor.uninstrument()


@pytest.mark.parametrize("output_type", ["any", "object", "string"])
@pytest.mark.parametrize("make", [Table, Array, Hostile])
def test_any_argument_and_result_reaches_the_caller(exporter, make, output_type):
    value, tool = make(), Echo()
    tool.output_type = output_type
    assert tool(value) is value
    assert tool(value=value) is value
    first, second = exporter.get_finished_spans()
    for span in (first, second):
        assert span.status.status_code.name == "OK"
        assert span.attributes["gen_ai.tool.name"] == "echo"
        assert "output.value" in span.attributes


def test_what_can_be_read_is_still_recorded(exporter):
    tool = Echo()
    tool(Table())
    tool(Array())
    table, array = exporter.get_finished_spans()
    assert "2030-01-02" in table.attributes["output.value"]
    assert "Array(1, 2)" in array.attributes["output.value"]


def test_tool_parameters_can_have_any_name(exporter):
    assert Echo()(value=1, args=2, source=3, method=4, step=5) == 1
    (span,) = exporter.get_finished_spans()
    assert '"source": 3' in span.attributes["input.value"]


def test_a_wrong_call_raises_the_librarys_own_error(exporter):
    with pytest.raises(TypeError, match="forward"):
        Echo()(1, 2, 3, 4, 5, 6)
    (span,) = exporter.get_finished_spans()
    assert span.status.status_code.name == "ERROR"
