"""A package that turns any object into JSON is known here, and runs the shared cases.

``harness/application_objects.py`` has the objects. ``harness/object_converters.txt`` names every function under
``python/`` that opens an object of any class: with ``vars()`` or ``__dict__``, with ``dataclasses.asdict()``, or with
a ``to_dict()``, ``dict()`` or ``model_dump()`` that it looks for by name. For a new function: run the cases of
``harness.application_objects`` in the tests of its package, then add its line.
"""

import ast
from pathlib import Path

import pytest

from tests.harness.application_objects import NOT_IN_TEXT, OBJECTS

PYTHON = Path(__file__).resolve().parents[1]
KNOWN = PYTHON / "tests" / "harness" / "object_converters.txt"
METHODS = {"to_dict", "dict", "model_dump", "_asdict"}


def called(node):
    if not isinstance(node, ast.Call):
        return ""
    return getattr(node.func, "id", getattr(node.func, "attr", ""))


def opens_any_object(function):
    for node in ast.walk(function):
        name = called(node)
        if name in {"asdict", "is_dataclass"}:
            return True
        if name in {"hasattr", "getattr"} and any(isinstance(arg, ast.Constant) and arg.value in METHODS for arg in node.args[1:2]):
            return True
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)) and METHODS & {getattr(item, "value", None) for item in node.elts if isinstance(item, ast.Constant)}:
            return True
        if isinstance(node, ast.Return) and node.value is not None:
            parts = list(ast.walk(node.value))
            if any(isinstance(part, ast.Attribute) and part.attr == "__dict__" or called(part) == "vars" for part in parts):
                return True
    return False


def converters(source, path):
    def visit(node, prefix):
        for child in ast.iter_child_nodes(node):
            named = isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            if named and not isinstance(child, ast.ClassDef) and opens_any_object(child):
                yield f"{path}::{prefix}{child.name}"
            yield from visit(child, f"{prefix}{child.name}." if named else prefix)

    return visit(ast.parse(source), "")


def test_every_converter_is_known():
    files = [*PYTHON.glob("fi_instrumentation/**/*.py"), *PYTHON.glob("frameworks/*/traceai_*/**/*.py")]
    found = {name for file in files for name in converters(file.read_text("utf-8"), file.relative_to(PYTHON).as_posix())}
    assert len(found) > 40, "the packages were not read"
    new = sorted(found - set(KNOWN.read_text("utf-8").split()))
    assert not new, (
        "These functions open an object of any class. Run the cases of tests/harness/application_objects.py in the "
        f"tests of the package, then add the lines to {KNOWN.relative_to(PYTHON)}:\n" + "\n".join(new)
    )


@pytest.mark.parametrize(
    "body,opens",
    [
        ("return vars(value)", True),
        ("return value.__dict__", True),
        ("return {k: v for k, v in vars(value).items()}", True),
        ("return dataclasses.asdict(value)", True),
        ("if hasattr(value, 'model_dump'): return value.model_dump()", True),
        ("for name in ('to_dict', 'dict'): getattr(value, name)()", True),
        ("return str(value)", False),
        ("return response.model_dump()", False),
    ],
)
def test_what_counts_as_a_converter(body, opens):
    assert list(converters(f"class A:\n    def convert(value):\n        {body}", "a.py")) == (["a.py::A.convert"] if opens else [])


@pytest.mark.parametrize("item,text,inside", OBJECTS)
def test_the_objects_do_not_write_what_they_hold(item, text, inside):
    if text.startswith("<"):
        pytest.raises(RuntimeError, str, item)
    else:
        assert (str(item), repr(item)) == (text, inside)
    assert NOT_IN_TEXT not in text + inside
