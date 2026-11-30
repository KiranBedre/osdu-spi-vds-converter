"""Static checks that the SEGY-to-VDS DAG never forwards a raw userId to OSDU clients.

The DAG file is a Jinja template (``{| ... |}`` placeholders), so it is rendered
with dummy values and inspected with ``ast``. No Airflow install is needed.
"""
import ast
import pathlib
import re

import pytest

DAG_PATH = (
    pathlib.Path(__file__).resolve().parents[1]
    / "src"
    / "dags"
    / "segy_to_vds_ssdms_conversion_dag.py"
)
SANITIZER = "sanitize_impersonation_user_id"
CLIENTS = {"RecordClient", "SearchClient"}
TASKS_WITH_CLIENTS = ("pre_conversion", "post_conversion")


@pytest.fixture(scope="module")
def tree() -> ast.Module:
    source = DAG_PATH.read_text()
    rendered = re.sub(r"\{\|.*?\|\}", "None", source, flags=re.DOTALL)
    return ast.parse(rendered)


def _function(tree: ast.Module, name: str) -> ast.FunctionDef:
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{name} not found in {DAG_PATH}")


def _call_name(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _is_user_id_get(node: ast.AST) -> bool:
    """True for ``<something>.get("userId")``."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and bool(node.args)
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "userId"
    )


def test_sanitizer_is_imported(tree):
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.module == "osdu_airflow.utils.auth_utils"
        for alias in node.names
    }
    assert SANITIZER in imported


@pytest.mark.parametrize("task_name", TASKS_WITH_CLIENTS)
def test_user_id_is_sanitized_before_use(tree, task_name):
    func = _function(tree, task_name)
    assignments = [
        node
        for node in ast.walk(func)
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "user_id" for t in node.targets)
    ]
    assert assignments, f"{task_name} does not assign user_id"
    for assignment in assignments:
        value = assignment.value
        assert isinstance(value, ast.Call) and _call_name(value) == SANITIZER, (
            f"{task_name}: user_id must come from {SANITIZER}()"
        )
        assert any(_is_user_id_get(arg) for arg in value.args), (
            f"{task_name}: {SANITIZER}() must wrap execution_context.get('userId')"
        )


@pytest.mark.parametrize("task_name", TASKS_WITH_CLIENTS)
def test_clients_receive_sanitized_user_id(tree, task_name):
    func = _function(tree, task_name)
    client_calls = [
        node
        for node in ast.walk(func)
        if isinstance(node, ast.Call) and _call_name(node) in CLIENTS
    ]
    assert client_calls, f"{task_name} builds no OSDU clients"
    for call in client_calls:
        user_id_kw = [kw for kw in call.keywords if kw.arg == "user_id"]
        assert len(user_id_kw) == 1, f"{_call_name(call)} must receive user_id"
        value = user_id_kw[0].value
        assert isinstance(value, ast.Name) and value.id == "user_id", (
            f"{_call_name(call)} must receive the sanitized user_id variable"
        )


def test_raw_user_id_is_never_passed_to_a_client(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_name(node) in CLIENTS:
            for kw in node.keywords:
                assert not _is_user_id_get(kw.value), (
                    f"{_call_name(node)} gets a raw execution_context userId"
                )
