from __future__ import annotations

import ast
import importlib.metadata
from collections.abc import Iterator
from pathlib import Path

from django.conf import settings
from statemachine import StateMachine

from catalog.fsm import BookCopyStateMachine

PROJECT_ROOT = Path(__file__).resolve().parents[2]
APP_NAMES = ("accounts", "catalog", "circulation", "audit", "web", "config")
ASYNC_TYPE_NAMES = frozenset(
    {"Awaitable", "Coroutine", "AsyncIterator", "AsyncGenerator", "AsyncIterable"}
)


def _iter_python_files(root: Path) -> Iterator[Path]:
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        yield path


def _resolve_relative_base(path: Path, node: ast.ImportFrom) -> str:
    package_parts = list(path.parent.relative_to(PROJECT_ROOT).parts)
    up = node.level - 1
    if up > len(package_parts):
        return ""
    base_parts = package_parts[: len(package_parts) - up]
    if node.module:
        base_parts.extend(node.module.split("."))
    return ".".join(base_parts)


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            base = (node.module or "") if node.level == 0 else _resolve_relative_base(path, node)
            if base:
                imports.add(base)
            for alias in node.names:
                if base:
                    imports.add(f"{base}.{alias.name}")
                else:
                    imports.add(alias.name)
    return imports


def _imports_by_app() -> dict[str, dict[Path, set[str]]]:
    result: dict[str, dict[Path, set[str]]] = {}
    for app_name in APP_NAMES:
        app_dir = PROJECT_ROOT / app_name
        result[app_name] = {path: _imported_modules(path) for path in _iter_python_files(app_dir)}
    return result


def _matches(name: str, prefix: str) -> bool:
    return name == prefix or name.startswith(f"{prefix}.")


def _contains_message(path: Path, forbidden: str) -> bool:
    return forbidden in path.read_text(encoding="utf-8")


def test_forbidden_cross_app_imports() -> None:
    imports_by_app = _imports_by_app()

    for path, imports in imports_by_app["accounts"].items():
        for forbidden in ("catalog", "circulation"):
            assert not any(_matches(name, forbidden) for name in imports), (
                f"accounts must not import {forbidden} in {path}: {sorted(imports)}"
            )

    for path, imports in imports_by_app["catalog"].items():
        assert not any(_matches(name, "circulation") for name in imports), (
            f"catalog must not import circulation in {path}: {sorted(imports)}"
        )

    for path, imports in imports_by_app["circulation"].items():
        for forbidden in ("accounts.tokens", "accounts.identity", "accounts.runtime"):
            assert not any(_matches(name, forbidden) for name in imports), (
                f"circulation domain module must not use {forbidden} in {path}: {sorted(imports)}"
            )

    for path, imports in imports_by_app["audit"].items():
        for forbidden in (
            "accounts.services",
            "accounts.identity",
            "accounts.tokens",
            "accounts.runtime",
            "accounts.access",
            "catalog",
            "circulation",
        ):
            assert not any(_matches(name, forbidden) for name in imports), (
                f"audit must not import application services {forbidden} in {path}: "
                f"{sorted(imports)}"
            )

    web_dir = PROJECT_ROOT / "web"
    assert not (web_dir / "models.py").exists()
    assert not (web_dir / "migrations").exists()
    assert not any(path.name == "models.py" for path in web_dir.rglob("*.py"))


def test_sync_only_execution_and_contract_annotations() -> None:
    violations: list[str] = []
    for app_name in APP_NAMES:
        for path in _iter_python_files(PROJECT_ROOT / app_name):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.AsyncFunctionDef):
                    violations.append(f"async def {node.name} in {path}:{node.lineno}")
                elif isinstance(node, (ast.Await, ast.AsyncFor, ast.AsyncWith)):
                    line_number = getattr(node, "lineno", 0)
                    violations.append(f"{type(node).__name__} in {path}:{line_number}")
                elif isinstance(node, ast.comprehension) and bool(node.is_async):
                    violations.append(
                        f"async comprehension in {path}:{getattr(node.target, 'lineno', 0)}"
                    )
                elif isinstance(node, ast.ImportFrom):
                    for alias in node.names:
                        if alias.name in ASYNC_TYPE_NAMES:
                            violations.append(
                                f"async contract type import {alias.name} in {path}:{node.lineno}"
                            )
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    annotations = [node.returns]
                    annotations.extend(
                        arg.annotation for arg in node.args.args if arg.annotation is not None
                    )
                    annotations.extend(
                        arg.annotation for arg in node.args.kwonlyargs if arg.annotation is not None
                    )
                    for annotation in annotations:
                        if annotation is None:
                            continue
                        for inner in ast.walk(annotation):
                            if isinstance(inner, ast.Name) and inner.id in ASYNC_TYPE_NAMES:
                                violations.append(
                                    f"async annotation {inner.id} in {path}:{node.lineno}"
                                )
                            elif (
                                isinstance(inner, ast.Attribute) and inner.attr in ASYNC_TYPE_NAMES
                            ):
                                violations.append(
                                    f"async annotation {inner.attr} in {path}:{node.lineno}"
                                )
                            elif (
                                isinstance(inner, ast.Constant)
                                and isinstance(inner.value, str)
                                and any(name in inner.value for name in ASYNC_TYPE_NAMES)
                            ):
                                violations.append(
                                    f"async annotation string in {path}:{node.lineno}"
                                )
            assert not _contains_message(path, "DJANGO_ALLOW_ASYNC_UNSAFE"), (
                f"DJANGO_ALLOW_ASYNC_UNSAFE is forbidden in MVP: {path}"
            )

    assert not violations, "\n".join(violations)
    assert settings.WSGI_APPLICATION == "config.wsgi.application"
    assert not hasattr(settings, "ASGI_APPLICATION")
    assert (PROJECT_ROOT / "config" / "wsgi.py").exists()
    assert not (PROJECT_ROOT / "config" / "asgi.py").exists()


def test_book_copy_fsm_uses_python_statemachine_v3() -> None:
    version = importlib.metadata.version("python-statemachine")
    assert version.split(".", maxsplit=1)[0] == "3", version

    fsm_path = PROJECT_ROOT / "catalog" / "fsm.py"
    fsm_imports = _imported_modules(fsm_path)
    assert any(_matches(name, "statemachine") for name in fsm_imports), sorted(fsm_imports)
    assert "statemachine.State" in fsm_imports
    assert "statemachine.StateMachine" in fsm_imports

    tree = ast.parse(fsm_path.read_text(encoding="utf-8"))
    send_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "send"
    ]
    assert send_calls, "catalog.fsm must drive transitions through python-statemachine send()"

    assert issubclass(BookCopyStateMachine, StateMachine)

    banned_fsm_modules = ("transitions", "django_fsm", "django_fsm_log", "xstate")
    for app_name in APP_NAMES:
        for path in _iter_python_files(PROJECT_ROOT / app_name):
            imports = _imported_modules(path)
            for banned in banned_fsm_modules:
                assert not any(_matches(name, banned) for name in imports), (
                    f"Alternative FSM library {banned} is forbidden in {path}"
                )

    pyproject = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "python-statemachine==3." in pyproject


def test_qa_concurrency_harness_does_not_sleep() -> None:
    qa_dir = PROJECT_ROOT / "tests" / "qa"
    for path in _iter_python_files(qa_dir):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Attribute) and func.attr == "sleep":
                    raise AssertionError(
                        f"time.sleep() is forbidden in QA harness: {path}:{node.lineno}"
                    )
                if isinstance(func, ast.Name) and func.id == "sleep":
                    raise AssertionError(
                        f"sleep() is forbidden in QA harness: {path}:{node.lineno}"
                    )
