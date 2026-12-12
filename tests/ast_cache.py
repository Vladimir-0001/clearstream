"""Shared read-only AST & source cache for tree-scanner tests.

Keyed by ``(resolved_path, mtime_ns, size)`` so any edit on disk invalidates immediately, while
multiple tree-scanner tests in the same pytest worker avoid re-reading, re-parsing, and re-walking
the same ~560 Python files (``app/`` + ``tests/``) four times. Purely a read-only parse/walk cache
— never skips any file or check.
"""

from __future__ import annotations

import ast
from pathlib import Path

_CACHE: dict[tuple[str, int, int], tuple[str, ast.Module]] = {}
_CACHED_TREE_IDS: set[int] = set()
_NODES: dict[int, tuple[ast.AST, ...]] = {}


def read_and_parse(path: Path, filename: str | None = None) -> tuple[str, ast.Module]:
    """Return ``(source, ast.Module)`` for ``path``, cached by ``(resolved_path, mtime_ns, size)``."""
    resolved = path.resolve()
    st = resolved.stat()
    key = (str(resolved), st.st_mtime_ns, st.st_size)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    source = resolved.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=filename or str(resolved))
    _CACHE[key] = (source, tree)
    _CACHED_TREE_IDS.add(id(tree))
    return source, tree


def parse_file(path: Path, filename: str | None = None) -> ast.Module:
    """Return the cached read-only ``ast.Module`` for ``path``."""
    return read_and_parse(path, filename=filename)[1]


def walk_nodes(tree: ast.AST) -> tuple[ast.AST, ...]:
    """Return ``tuple(ast.walk(tree))``, memoized for cached read-only modules."""
    tree_id = id(tree)
    if tree_id in _CACHED_TREE_IDS:
        nodes = _NODES.get(tree_id)
        if nodes is None:
            nodes = tuple(ast.walk(tree))
            _NODES[tree_id] = nodes
        return nodes
    return tuple(ast.walk(tree))


def is_cached_tree(tree: ast.AST) -> bool:
    """True when ``tree`` is an immutable module held in ``_CACHE``."""
    return id(tree) in _CACHED_TREE_IDS
