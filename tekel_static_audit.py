#!/usr/bin/env python3
"""TEKEL static runtime guard audit.

Small zero-dependency AST check used to catch defects that py_compile does not
catch, especially undefined names inside rarely executed runtime branches.
It is intentionally conservative and project-local; it is not a replacement for
Pylance/pyright, but it guards the exact class of bug fixed in V8.13.
"""
from __future__ import annotations

import argparse
import ast
import builtins
import json
import sys
from pathlib import Path
from typing import List, Set, Tuple

def project_python_files(root: Path) -> List[Path]:
    """Return every project-owned Python source, excluding generated environments."""
    excluded_parts = {"__pycache__", ".venv", "venv", ".git", ".tekel_update_backups"}
    return sorted(
        path
        for path in root.rglob("*.py")
        if path.is_file() and not any(part in excluded_parts for part in path.relative_to(root).parts)
    )


Issue = Tuple[str, int, int, str]


def _add_target(target: ast.AST, names: Set[str]) -> None:
    if isinstance(target, ast.Name):
        names.add(target.id)
    elif isinstance(target, (ast.Tuple, ast.List)):
        for item in target.elts:
            _add_target(item, names)


class ModuleDefinitionCollector(ast.NodeVisitor):
    def __init__(self) -> None:
        self.names: Set[str] = set(dir(builtins)) | {
            "__name__",
            "__file__",
            "__package__",
            "__doc__",
            "__annotations__",
        }

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.names.add(alias.asname or alias.name.split(".")[0])

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            if alias.name != "*":
                self.names.add(alias.asname or alias.name)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.names.add(node.name)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.names.add(node.name)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.names.add(node.name)

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            _add_target(target, self.names)
        self.visit(node.value)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        _add_target(node.target, self.names)
        if node.value is not None:
            self.visit(node.value)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        _add_target(node.target, self.names)
        self.visit(node.value)

    def visit_For(self, node: ast.For) -> None:
        _add_target(node.target, self.names)
        self.generic_visit(node)

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        _add_target(node.target, self.names)
        self.generic_visit(node)

    def visit_With(self, node: ast.With) -> None:
        for item in node.items:
            if item.optional_vars is not None:
                _add_target(item.optional_vars, self.names)
        self.generic_visit(node)

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
        for item in node.items:
            if item.optional_vars is not None:
                _add_target(item.optional_vars, self.names)
        self.generic_visit(node)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name:
            self.names.add(node.name)
        self.generic_visit(node)


def _collect_scope_bound_names(node: ast.AST) -> Set[str]:
    names: Set[str] = set()

    class Collector(ast.NodeVisitor):
        def visit_Import(self, node: ast.Import) -> None:
            for alias in node.names:
                names.add(alias.asname or alias.name.split(".")[0])

        def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
            for alias in node.names:
                if alias.name != "*":
                    names.add(alias.asname or alias.name)

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            names.add(node.name)
            # Do not descend into nested function body for the current scope.

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            names.add(node.name)

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            names.add(node.name)

        def visit_arg(self, node: ast.arg) -> None:
            names.add(node.arg)

        def visit_Assign(self, node: ast.Assign) -> None:
            for target in node.targets:
                _add_target(target, names)
            self.visit(node.value)

        def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
            _add_target(node.target, names)
            if node.value is not None:
                self.visit(node.value)

        def visit_AugAssign(self, node: ast.AugAssign) -> None:
            _add_target(node.target, names)
            self.visit(node.value)

        def visit_For(self, node: ast.For) -> None:
            _add_target(node.target, names)
            self.generic_visit(node)

        def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
            _add_target(node.target, names)
            self.generic_visit(node)

        def visit_With(self, node: ast.With) -> None:
            for item in node.items:
                if item.optional_vars is not None:
                    _add_target(item.optional_vars, names)
            self.generic_visit(node)

        def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
            for item in node.items:
                if item.optional_vars is not None:
                    _add_target(item.optional_vars, names)
            self.generic_visit(node)

        def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
            if node.name:
                names.add(node.name)
            self.generic_visit(node)

        def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
            _add_target(node.target, names)
            self.visit(node.value)

        def _visit_comprehension(self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp) -> None:
            for generator in node.generators:
                _add_target(generator.target, names)
            self.generic_visit(node)

        def visit_ListComp(self, node: ast.ListComp) -> None:
            self._visit_comprehension(node)

        def visit_SetComp(self, node: ast.SetComp) -> None:
            self._visit_comprehension(node)

        def visit_DictComp(self, node: ast.DictComp) -> None:
            self._visit_comprehension(node)

        def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
            self._visit_comprehension(node)

    body: List[ast.stmt]
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        args = node.args
        for arg in getattr(args, "posonlyargs", []) + args.args + args.kwonlyargs:
            names.add(arg.arg)
        if args.vararg is not None:
            names.add(args.vararg.arg)
        if args.kwarg is not None:
            names.add(args.kwarg.arg)
        body = node.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else []
    elif isinstance(node, ast.ClassDef):
        body = node.body
    else:
        body = []

    collector = Collector()
    for statement in body:
        collector.visit(statement)
    return names


class UndefinedNameChecker(ast.NodeVisitor):
    def __init__(self, module_names: Set[str], file_name: str) -> None:
        self.module_names = module_names
        self.file_name = file_name
        self.scope_stack: List[Set[str]] = []
        self.issues: List[Issue] = []

    def _allowed_names(self) -> Set[str]:
        allowed = set(self.module_names)
        for scope in self.scope_stack:
            allowed.update(scope)
        return allowed

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.scope_stack.append(_collect_scope_bound_names(node))
        for statement in node.body:
            self.visit(statement)
        self.scope_stack.pop()

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.scope_stack.append(_collect_scope_bound_names(node))
        for statement in node.body:
            self.visit(statement)
        self.scope_stack.pop()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.scope_stack.append(_collect_scope_bound_names(node))
        for statement in node.body:
            self.visit(statement)
        self.scope_stack.pop()

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self.scope_stack.append(_collect_scope_bound_names(node))
        self.visit(node.body)
        self.scope_stack.pop()

    def _visit_comprehension(self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp) -> None:
        scope: Set[str] = set()
        for generator in node.generators:
            _add_target(generator.target, scope)
        self.scope_stack.append(scope)
        self.generic_visit(node)
        self.scope_stack.pop()

    def visit_ListComp(self, node: ast.ListComp) -> None:
        self._visit_comprehension(node)

    def visit_SetComp(self, node: ast.SetComp) -> None:
        self._visit_comprehension(node)

    def visit_DictComp(self, node: ast.DictComp) -> None:
        self._visit_comprehension(node)

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        self._visit_comprehension(node)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            if node.id not in self._allowed_names() and not node.id.startswith("__"):
                self.issues.append((self.file_name, node.lineno, node.col_offset, node.id))


def audit_file(path: Path) -> List[Issue]:
    tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
    module_collector = ModuleDefinitionCollector()
    module_collector.visit(tree)
    checker = UndefinedNameChecker(module_collector.names, path.name)
    checker.visit(tree)
    return checker.issues


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description="TEKEL project-local undefined-name AST audit")
    parser.add_argument("root", nargs="?", default=".", help="Project root (default: current directory)")
    parser.add_argument("--json-out", default="", help="Optional path where the JSON report is written")
    args = parser.parse_args(argv[1:])

    root = Path(args.root).resolve()
    files = project_python_files(root)
    issues: List[Issue] = []
    for path in files:
        issues.extend(audit_file(path))

    payload = {
        "root": str(root),
        "checked_files": [path.relative_to(root).as_posix() for path in files],
        "issue_count": len(issues),
        "issues": [
            {"file": file_name, "line": line, "column": column, "name": name}
            for file_name, line, column, name in issues
        ],
    }
    rendered = json.dumps(payload, indent=2, ensure_ascii=False)
    print(rendered)
    if args.json_out:
        out_path = Path(args.json_out)
        if not out_path.is_absolute():
            out_path = root / out_path
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered + "\n", encoding="utf-8")
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
