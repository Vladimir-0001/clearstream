"""CI lint: every store that more than one request can reach is classified in app/privacy_manifest.py.

Day 26 needed four privacy rounds because shared caches kept turning up one layer down after each fix (the Cinemeta
rows, ``_details``, ``_title_bodies``, ``ReleaseFinder._cache``, the local index's answer cache, ``_finished_cache``):
each let one family account learn what another searched for or opened, through content or answer time
(docs/SECURITY.md "Day 26: PT-88", card rule 9). This scan finds them all, so a new one can't go unseen.

What counts as a store (static, by the ast of every file under app/):
- **module**: a module-level dict, set, list, OrderedDict, deque... that a function mutates (``X[k] = v``,
  ``X.add()``, ``X.setdefault()``...), or any module-level name a function rebinds with ``global``. A container
  only built at import (a constant table) is not a store;
- **lru**: a function or method decorated with ``functools.lru_cache``/``cache``;
- **state**: an attribute assigned on the AppState (``state._x = ...``, ``setattr(state, "_x", ...)``) that isn't
  one of its dataclass fields; a ``setattr`` with a computed name is one store per function;
- **attr**: a container attribute of a long-lived object (an AppState field's class, a class made at module level,
  in a ``build_*`` function or stored on the state, and every class those keep in ``self.x``), mutated outside
  ``__init__`` or created outside it; and a class-level container that a method mutates.

The manifest gives each one a scope. ``member`` needs a test that proves member A's use doesn't change member B's
answer or work (the member-A/B work-count test, docs/SECURITY.md "Privacy checklist"); ``member-unproven`` is
allowed only for the keys in ``DEBT``, which may only shrink. See docs/SECURITY.md "Privacy checklist" and
docs/CI.md (this is a tree scanner: it runs in the fast tier for every change under app/, apps/ or tests/).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

from app.privacy_manifest import DEBT, SCOPES, STORES
from tests.ast_cache import is_cached_tree, parse_file, read_and_parse, walk_nodes

NAS = Path(__file__).resolve().parent.parent
APP = NAS / "app"

CONTAINER_CALLS = {
    "dict", "set", "list", "bytearray", "OrderedDict", "defaultdict", "deque", "Counter", "ChainMap",
    "WeakValueDictionary", "WeakKeyDictionary", "WeakSet",
}
MUTATORS = {
    "append", "extend", "insert", "add", "update", "setdefault", "pop", "popitem", "clear", "remove", "discard",
    "move_to_end", "appendleft", "popleft", "extendleft", "rotate", "sort", "reverse", "difference_update",
    "intersection_update", "symmetric_difference_update", "__setitem__", "__delitem__",
}
# Annotations that say an attribute holds a collection (``dict[str, Title] | None``), whatever it starts as.
CONTAINER_TYPES = CONTAINER_CALLS | {"Dict", "List", "Set", "Mapping", "MutableMapping", "Sequence", "frozenset",
                                     "FrozenSet", "tuple", "Tuple"}
CACHE_DECORATORS = {"lru_cache", "cache", "functools.lru_cache", "functools.cache"}
# Names that hold the AppState (app/deps.py) in app code; ``request.state`` (Starlette's per-request state) is not one.
STATE_NAMES = {"state", "app_state", "self.state", "self._state", "request.app.state.cs", "app.state.cs",
               "_app.state.cs", "weakref.proxy(app_state)"}
HOW_TO = """\
How to classify a store (one entry in app/privacy_manifest.py STORES, key exactly as printed above):
  "member"           one account's data, kept apart per account (keyed by account, or one copy per member).
                     Name the member-A/B work-count test ("tests/test_x.py::test_name") that proves B's first use
                     costs what it costs when A never asked, and leaves A's next use unchanged (SECURITY.md
                     "Privacy checklist" items 1-5, caps shrunk to 1).
  "household"        shared by design: what every member is shown anyway (the library, Browse/Home slates, the
                     title index). Say why in the reason.
  "server"           no member data: config, locks, limiter buckets keyed by client, metrics, the server's own
                     background work.
  "none"             not reachable by more than one request (import-time only, a test seam).
  "member-unproven"  looks member-sensitive (a search, title, download or account in its key or value) but no test
                     proves it per member. Allowed only with its key in DEBT; that is follow-up work for its own PR.
Card rule 9: new shared state needs the member-A/B test before its first submit, so a new store should not land as
member-unproven."""


def dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        inner = dotted(node.value)
        return f"{inner}.{node.attr}" if inner else ""
    if isinstance(node, ast.Call):
        inner = dotted(node.func)
        return f"{inner}({', '.join(dotted(a) for a in node.args)})" if inner else ""
    return ""


def is_container(node: ast.AST | None, kinds: set[str] = CONTAINER_CALLS) -> bool:
    """A container display or a call making one (``kinds``: the builtins, plus the app's own subclasses of them)."""
    if isinstance(node, ast.Dict | ast.Set | ast.List | ast.DictComp | ast.SetComp | ast.ListComp):
        return True
    if isinstance(node, ast.Call):
        return dotted(node.func).rsplit(".", 1)[-1] in kinds
    return False


def is_state(node: ast.AST) -> bool:
    return dotted(node) in STATE_NAMES


def aliases(fn: ast.AST) -> dict[str, str]:
    """Local names bound to a store in ``fn``: ``kept = self._cache``, ``x = getattr(state, "_x", None)``."""
    out: dict[str, str] = {}
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            value = node.value
            if (isinstance(value, ast.Call) and dotted(value.func) == "getattr" and len(value.args) >= 2
                    and isinstance(value.args[1], ast.Constant)):
                source = f"{dotted(value.args[0])}.{value.args[1].value}"
            elif (isinstance(value, ast.Call) and dotted(value.func).endswith(".__dict__.setdefault") and value.args
                  and isinstance(value.args[0], ast.Constant)):  # cache = self.__dict__.setdefault("_x", {})
                source = f"{dotted(value.func).removesuffix('.__dict__.setdefault')}.{value.args[0].value}"
            elif isinstance(value, ast.Name | ast.Attribute):
                source = dotted(value)
            else:
                continue
            for t in targets:
                if isinstance(t, ast.Name) and source:
                    out[t.id] = source
    return out


def mutated_names(fn: ast.AST, mutators: set[str] | frozenset[str] = MUTATORS) -> set[str]:
    """Dotted names whose container ``fn`` changes: ``X[k] = v``, ``del X[k]``, ``X[k] += 1``, ``X.add(v)``...
    A change through a local alias counts for what it names."""
    out: set[str] = set()
    named: dict[str, str] = {}
    for node in ast.walk(fn):
        targets: list[ast.AST] = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AugAssign | ast.AnnAssign):
            targets = [node.target]
        elif isinstance(node, ast.Delete):
            targets = node.targets
        for target in targets:
            for t in ast.walk(target) if isinstance(target, ast.Tuple) else [target]:
                if isinstance(t, ast.Subscript):
                    out.add(dotted(t.value))
                elif isinstance(node, ast.AugAssign) and isinstance(t, ast.Name | ast.Attribute):
                    out.add(dotted(t))  # X += [...] / X |= {...} on a list or set changes it in place
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            value = node.value
            if (isinstance(value, ast.Call) and dotted(value.func) == "getattr" and len(value.args) >= 2
                    and isinstance(value.args[1], ast.Constant)):
                source = f"{dotted(value.args[0])}.{value.args[1].value}"
            elif (isinstance(value, ast.Call) and dotted(value.func).endswith(".__dict__.setdefault") and value.args
                  and isinstance(value.args[0], ast.Constant)):  # cache = self.__dict__.setdefault("_x", {})
                source = f"{dotted(value.func).removesuffix('.__dict__.setdefault')}.{value.args[0].value}"
            elif isinstance(value, ast.Name | ast.Attribute):
                source = dotted(value)
            else:
                source = ""
            if source:
                for t in targets:
                    if isinstance(t, ast.Name):
                        named[t.id] = source
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in mutators:
            out.add(dotted(node.func.value))
    out.discard("")
    return out | {named[n] for n in out if n in named}


def functions(tree: ast.AST) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    return [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]


def module_body(tree: ast.Module) -> list[ast.stmt]:
    """Top-level statements, those inside a top-level ``if``/``try``/``with`` included."""
    out: list[ast.stmt] = []
    todo = list(tree.body)
    while todo:
        stmt = todo.pop(0)
        out.append(stmt)
        if isinstance(stmt, ast.If):
            todo += stmt.body + stmt.orelse
        elif isinstance(stmt, ast.Try):
            todo += stmt.body + stmt.orelse + stmt.finalbody + [s for h in stmt.handlers for s in h.body]
        elif isinstance(stmt, ast.With):
            todo += stmt.body
    return out


def assigned(stmt: ast.stmt) -> list[tuple[str, ast.AST | None]]:
    if isinstance(stmt, ast.Assign):
        return [(t.id, stmt.value) for t in stmt.targets if isinstance(t, ast.Name)]
    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
        return [(stmt.target.id, stmt.value)]
    return []


_CHANGED_SHARED: dict[tuple[int, frozenset[str]], set[str]] = {}
_STATE_FILE_CACHE: dict[tuple[int, frozenset[str], frozenset[str]], tuple[dict[str, tuple[str, int]], set[str]]] = {}


class Tree:
    """Every file under ``root`` parsed once, with the class index the long-lived search needs."""

    def __init__(self, root: Path, files: dict[str, str] | None = None) -> None:
        if files is None:
            self.trees = {
                (rel := p.relative_to(root.parent).as_posix()): parse_file(p, filename=rel)
                for p in sorted(root.rglob("*.py"))
            }
        else:
            self.trees = {}
            for rel, src in files.items():
                candidate = root.parent / rel
                if candidate.is_file():
                    disk_src, disk_tree = read_and_parse(candidate, filename=rel)
                    if disk_src == src:
                        self.trees[rel] = disk_tree
                        continue
                self.trees[rel] = ast.parse(src, filename=rel)
        self.classes: dict[str, list[tuple[str, ast.ClassDef]]] = {}
        self.functions: dict[str, list[ast.FunctionDef | ast.AsyncFunctionDef]] = {}
        self._cached_fns: set[int] = set()
        for rel, tree in self.trees.items():
            cached = is_cached_tree(tree)
            fns: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
            for node in walk_nodes(tree):
                if isinstance(node, ast.ClassDef):
                    self.classes.setdefault(node.name, []).append((rel, node))
                elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                    fns.append(node)
                    if cached:
                        self._cached_fns.add(id(node))
            self.functions[rel] = fns
        # The app's own containers (ratelimit._LRU is an OrderedDict), so ``self._hits = _LRU(n)`` is one.
        self.kinds = set(CONTAINER_CALLS)
        while more := {name for name, defs in self.classes.items() if name not in self.kinds
                       and any(dotted(b).rsplit(".", 1)[-1] in self.kinds for _rel, c in defs for b in c.bases)}:
            self.kinds |= more
        # ... and their own methods change them (``_LRU.touch``).
        self.mutators = frozenset(MUTATORS | {m.name for name in self.kinds for _rel, c in self.classes.get(name, [])
                                              for m in c.body if isinstance(m, ast.FunctionDef | ast.AsyncFunctionDef)})
        self._changed: dict[int, set[str]] = {}  # by id(): the trees live as long as this Tree
        self._module_changes: dict[str, frozenset[str]] = {}

    def container(self, node: ast.AST | None) -> bool:
        return is_container(node, self.kinds)

    def changed(self, fn: ast.AST) -> set[str]:
        fn_id = id(fn)
        if fn_id not in self._changed:
            if fn_id in self._cached_fns:
                skey = (fn_id, self.mutators)
                found = _CHANGED_SHARED.get(skey)
                if found is None:
                    found = mutated_names(fn, self.mutators)
                    _CHANGED_SHARED[skey] = found
                self._changed[fn_id] = found
            else:
                self._changed[fn_id] = mutated_names(fn, self.mutators)
        return self._changed[fn_id]

    def module_changes(self, rel: str) -> frozenset[str]:
        if rel not in self._module_changes:
            self._module_changes[rel] = frozenset().union(*(self.changed(fn) for fn in self.functions[rel]))
        return self._module_changes[rel]

    def app_class(self, call: ast.AST) -> str | None:
        if isinstance(call, ast.Call):
            name = dotted(call.func).rsplit(".", 1)[-1]
            if name in self.classes and name not in self.kinds:
                return name
        return None


def scan_modules(tree: Tree) -> dict[str, tuple[str, int]]:
    found: dict[str, tuple[str, int]] = {}
    for rel, mod in tree.trees.items():
        containers = {name: stmt.lineno for stmt in module_body(mod) for name, value in assigned(stmt)
                      if tree.container(value)}
        everything = {name: stmt.lineno for stmt in module_body(mod) for name, _ in assigned(stmt)}
        changed = set(tree.module_changes(rel))
        rebound = {name for fn in tree.functions[rel] for node in ast.walk(fn) if isinstance(node, ast.Global)
                   for name in node.names}
        # Another module changing it through its import (``mod.X[k] = v``) counts too.
        stem = rel.removesuffix(".py").rsplit("/", 1)[-1]
        for other in tree.trees:
            if other != rel:
                changed |= {n.split(".", 1)[1] for n in tree.module_changes(other) if n.startswith(stem + ".")}
        for name, line in containers.items():
            if name in changed or name in rebound:
                found[f"{rel}:{name}"] = ("module", line)
        for name in rebound - set(containers):
            found[f"{rel}:{name}"] = ("module", everything.get(name, 0))
    return found


def scan_lru(tree: Tree) -> dict[str, tuple[str, int]]:
    found: dict[str, tuple[str, int]] = {}

    def visit(rel: str, node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                visit(rel, child, f"{prefix}{child.name}.")
            elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                for dec in child.decorator_list:
                    if dotted(dec.func if isinstance(dec, ast.Call) else dec) in CACHE_DECORATORS:
                        found[f"{rel}:{prefix}{child.name}()"] = ("lru", child.lineno)
                visit(rel, child, f"{prefix}{child.name}.")

    for rel, mod in tree.trees.items():
        visit(rel, mod, "")
    return found


def state_fields(tree: Tree) -> dict[str, str]:
    """AppState's dataclass fields and their class names (app/deps.py)."""
    for _rel, cls in tree.classes.get("AppState", []):
        return {s.target.id: dotted(s.annotation.left if isinstance(s.annotation, ast.BinOp) else s.annotation)
                for s in cls.body if isinstance(s, ast.AnnAssign) and isinstance(s.target, ast.Name)}
    return {}


def scan_state(tree: Tree) -> tuple[dict[str, tuple[str, int]], set[str]]:
    """Attributes set on the AppState, and the app classes stored there."""
    fields = frozenset(state_fields(tree))
    app_classes = frozenset(set(tree.classes) - tree.kinds)
    found: dict[str, tuple[str, int]] = {}
    kept: set[str] = set()
    for rel, fns in tree.functions.items():
        mod = tree.trees[rel]
        cached = is_cached_tree(mod)
        ckey = (id(mod), fields, app_classes)
        if cached and ckey in _STATE_FILE_CACHE:
            f_found, f_kept = _STATE_FILE_CACHE[ckey]
            for k, v in f_found.items():
                found.setdefault(k, v)
            kept |= f_kept
            continue
        f_found_local: dict[str, tuple[str, int]] = {}
        f_kept_local: set[str] = set()
        for fn in fns:
            made: dict[str, str] = {}
            state_name_assigns: list[str] = []
            for node in ast.walk(fn):
                pairs: list[tuple[str, ast.AST | None, int]] = []
                if isinstance(node, ast.Assign | ast.AnnAssign | ast.AugAssign):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    if isinstance(node, ast.Assign):
                        cls_val = tree.app_class(node.value)
                        has_state_target = False
                        for t in targets:
                            if isinstance(t, ast.Attribute) and is_state(t.value):
                                pairs.append((t.attr, node.value, node.lineno))
                                has_state_target = True
                            elif cls_val and isinstance(t, ast.Name):
                                made[t.id] = cls_val
                        if has_state_target and isinstance(node.value, ast.Name):
                            state_name_assigns.append(node.value.id)
                    else:
                        for t in targets:
                            if isinstance(t, ast.Attribute) and is_state(t.value):
                                pairs.append((t.attr, node.value, node.lineno))
                elif (isinstance(node, ast.Call) and dotted(node.func) == "setattr" and len(node.args) == 3
                      and is_state(node.args[0])):
                    arg = node.args[1]
                    name = arg.value if isinstance(arg, ast.Constant) else f"<{dotted(arg) or 'computed'} in {fn.name}>"
                    pairs.append((name, node.args[2], node.lineno))
                for name, value, line in pairs:
                    if name in fields:
                        continue
                    f_found_local.setdefault(f"state.{name}" if not name.startswith("<") else f"{rel}:state.{name}",
                                             ("state", line))
                    cls = tree.app_class(value) if value is not None else None
                    if cls:
                        f_kept_local.add(cls)
            # ``x = state._y = Foo()`` and ``found = Foo(); state._y = found`` both store a Foo.
            for var in state_name_assigns:
                if var in made:
                    f_kept_local.add(made[var])
        if cached:
            _STATE_FILE_CACHE[ckey] = (f_found_local, f_kept_local)
        for k, v in f_found_local.items():
            found.setdefault(k, v)
        kept |= f_kept_local
    return found, kept


def long_lived(tree: Tree, kept: set[str]) -> set[str]:
    """Classes whose instances live as long as the server (see the module docstring), closed over ``self.x = Foo()``
    and over subclasses (a provider made from a base class's list)."""
    live = {c for c in state_fields(tree).values() if c in tree.classes} | set(kept)
    for rel, mod in tree.trees.items():
        for stmt in module_body(mod):
            for _name, value in assigned(stmt):
                if (cls := tree.app_class(value)) and cls != "AppState":
                    live.add(cls)
        for fn in tree.functions[rel]:
            if fn.name.startswith("build_") or fn.name == "create_app":
                live |= {c for n in ast.walk(fn) if (c := tree.app_class(n)) and c != "AppState"}
    self_made: dict[str, set[str]] = {}
    subclasses: dict[str, set[str]] = {}
    for name, defs in tree.classes.items():
        made_in_cls: set[str] = set()
        for _rel, cls in defs:
            for b in cls.bases:
                subclasses.setdefault(dotted(b).rsplit(".", 1)[-1], set()).add(name)
            for node in ast.walk(cls):
                if (isinstance(node, ast.Assign) and (c := tree.app_class(node.value))
                        and any(isinstance(t, ast.Attribute) and dotted(t.value) == "self" for t in node.targets)):
                    made_in_cls.add(c)
        if made_in_cls:
            self_made[name] = made_in_cls
    # Made for a long-lived object's constructor: ``Gate(Pieces(state.qbit))`` keeps its Pieces.
    nested_calls: dict[str, set[str]] = {}
    for mod in tree.trees.values():
        for node in walk_nodes(mod):
            if (outer := tree.app_class(node)) is not None:
                inner = {c for arg in ast.walk(node) if arg is not node and (c := tree.app_class(arg))}
                if inner:
                    nested_calls.setdefault(outer, set()).update(inner)
    while True:
        more = set(live)
        for name in live:
            more |= self_made.get(name, set())
            more |= subclasses.get(name, set())
            more |= nested_calls.get(name, set())
        if more == live:
            return live
        live = more


# Calls that only read a container handed to them.
READERS = {"len", "sorted", "list", "tuple", "set", "frozenset", "dict", "iter", "next", "any", "all", "sum", "min",
           "max", "enumerate", "zip", "reversed", "isinstance", "bool", "str", "repr", "print", "id", "hash"}


def self_targets(node: ast.AST) -> list[str]:
    targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
    return [t.attr for t in targets if isinstance(t, ast.Attribute) and dotted(t.value) == "self"]


def touched(tree: Tree, methods: list[ast.FunctionDef | ast.AsyncFunctionDef]) -> set[str]:
    """``self`` attributes that a method other than ``__init__`` changes, rebinds, or hands to a helper that may change
    them (``_remember(self._dead, ...)``)."""
    out: set[str] = set()
    for m in methods:
        if m.name == "__init__":
            continue
        out |= {n.split(".", 1)[1] for n in tree.changed(m) if n.startswith("self.") and n.count(".") == 1}
        for node in ast.walk(m):
            out.update(self_targets(node))
            if isinstance(node, ast.Call) and dotted(node.func) not in READERS:
                out |= {a.attr for a in [*node.args, *(k.value for k in node.keywords)]
                        if isinstance(a, ast.Attribute) and dotted(a.value) == "self"}
    return out


def scan_attrs(tree: Tree, live: set[str]) -> dict[str, tuple[str, int]]:
    found: dict[str, tuple[str, int]] = {}
    # Attributes changed from outside their class (``state.releases._inflight.pop(k)``), by attribute name.
    outside = {n.rsplit(".", 1)[1] for rel in tree.trees for n in tree.module_changes(rel)
               if "." in n and not n.startswith("self.")}
    for name, defs in tree.classes.items():
        for rel, cls in defs:
            methods = [m for m in cls.body if isinstance(m, ast.FunctionDef | ast.AsyncFunctionDef)]
            changed = touched(tree, methods)
            # A class-level container is shared by every instance, long-lived or not.
            for stmt in cls.body:
                for attr, value in assigned(stmt):
                    if tree.container(value) and attr in changed:
                        found[f"{rel}:{name}.{attr}"] = ("attr", stmt.lineno)
            if name not in live:
                continue
            for m in methods:
                for node in ast.walk(m):
                    if not isinstance(node, ast.Assign | ast.AnnAssign):
                        continue
                    # ``self._index: dict[str, Title] | None = None``, built later: a store by its annotation.
                    typed = isinstance(node, ast.AnnAssign) and bool(
                        CONTAINER_TYPES & {dotted(n).rsplit(".", 1)[-1] for n in ast.walk(node.annotation)})
                    if tree.container(node.value) or typed:
                        for attr in self_targets(node):
                            if attr in changed or attr in outside or m.name != "__init__":
                                found.setdefault(f"{rel}:{name}.{attr}", ("attr", node.lineno))
    return found


TABLE = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(\w+)", re.IGNORECASE)


def scan_tables(tree: Tree) -> dict[str, tuple[str, int]]:
    """The SQLite tables (every request shares the one database; PT-88's Cinemeta rows were ``entertainment_cache``)."""
    found: dict[str, tuple[str, int]] = {}
    for mod in tree.trees.values():
        for node in walk_nodes(mod):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                for match in TABLE.finditer(node.value):
                    found.setdefault(f"table:{match.group(1)}", ("table", node.lineno))
    return found


def scan(tree: Tree | None = None) -> dict[str, tuple[str, int]]:
    """Every store, as ``key -> (kind, line)``."""
    tree = tree or Tree(APP)
    state, kept = scan_state(tree)
    return {**scan_modules(tree), **scan_lru(tree), **state, **scan_attrs(tree, long_lived(tree, kept)),
            **scan_tables(tree)}


def named_tests() -> set[str]:
    """``tests/test_x.py::test_name`` for every test function in the suite."""
    return {f"tests/{path.name}::{name}" for path in sorted((NAS / "tests").glob("test_*.py"))
            for name in TEST_DEF.findall(path.read_text())}  # a regex: parsing 470 files took a second


TEST_DEF = re.compile(r"^\s*(?:async\s+)?def\s+(test_\w+)", re.MULTILINE)


def problems(found: dict[str, tuple[str, int]], stores: dict[str, dict[str, object]], debt: list[str],
             tests: set[str]) -> dict[str, str]:
    """What is wrong with the manifest against the tree, by check; an empty message is a pass."""
    def listed(title: str, lines: list[str], how: str = "") -> str:
        return (title + "\n  " + "\n  ".join(lines) + ("\n\n" + how if how else "")) if lines else ""

    def names(entry: dict[str, object]) -> list[str]:
        named = entry.get("test")
        return [named] if isinstance(named, str) else [str(n) for n in named or []]  # type: ignore[attr-defined]

    unproven = sorted(k for k, e in stores.items() if e.get("scope") == "member-unproven")
    return {
        "unlisted": listed("A store more than one request can reach is not in app/privacy_manifest.py STORES:",
                           [f"{k}  ({kind}, line {line})" for k, (kind, line) in sorted(found.items())
                            if k not in stores], HOW_TO),
        "stale": listed("These stores are gone or renamed: delete or rename their entries in "
                        "app/privacy_manifest.py STORES (and DEBT):", [k for k in stores if k not in found]),
        "scope": listed(f"Each entry needs a scope from {sorted(SCOPES)} and a one-line reason:",
                        [f"{k}: {e!r}" for k, e in stores.items()
                         if e.get("scope") not in SCOPES or len(str(e.get("reason", "")).strip()) < 10], HOW_TO),
        "member test": listed('A "member" store names the member-A/B test that proves it ("tests/test_x.py::name"); '
                              "these name none, or one that doesn't exist:",
                              [f"{k}: test={e.get('test')!r}" for k, e in stores.items() if e.get("scope") == "member"
                               and (not names(e) or any(n not in tests for n in names(e)))], HOW_TO),
        "debt": listed("member-unproven is allowed only for the stores in DEBT, which may only shrink: prove these "
                       "per member (card rule 9), or classify them honestly:", [k for k in unproven if k not in debt]),
        "paid": listed("Proven or reclassified: delete these from DEBT:",
                       [k for k in debt if stores.get(k, {}).get("scope") != "member-unproven"]),
    }


# One test per scan, not one per check: under pytest-xdist each worker would scan the tree again.
def test_the_manifest_matches_the_tree() -> None:
    failed = [text for text in problems(scan(), STORES, DEBT, named_tests()).values() if text]
    assert not failed, "\n\n".join(failed)


SAMPLE = {
    "app/deps.py": '''
class AppState:
    settings: Settings
    catalog: Catalog
''',
    "app/sample.py": '''
import functools
from collections import OrderedDict

LABELS = {"a": 1}                 # a constant: never changed
_seen = {}                        # changed by a request: a store
_order = OrderedDict()            # changed by another module: a store
_last = None                      # rebound with global: a store
TABLE = {}
for _k in "ab":
    TABLE[_k] = 1                 # built at import only: not a store

def remember(key, value):
    global _last
    _seen[key] = value
    _last = key

@functools.lru_cache(maxsize=8)
def parsed(text):
    return text

class Catalog:
    shared = []                   # class-level and appended to: a store
    def __init__(self):
        self._rows = {}           # a long-lived object's container, changed in a method: a store
        self._names = ("a",)      # not a container
        self.helper = Helper()
    def get(self, key):
        self._rows[key] = 1
        self.shared.append(key)

class Helper:                     # kept by a long-lived Catalog, so long-lived too
    def __init__(self):
        self.done = set()
    def mark(self, key):
        self.done.add(key)

class PerRequest:                 # never kept: its containers are not stores
    def __init__(self):
        self.items = []
    def add(self, x):
        self.items.append(x)

class _LRU(OrderedDict):          # the app's own container (ratelimit._LRU)
    def touch(self, key, value):
        self[key] = value

def _remember(kept, key):
    kept[key] = None

class Finder:                     # made at module level: long-lived
    def __init__(self):
        self._hits = _LRU()       # changed by its own method: a store
        self._dead = OrderedDict()   # changed by a helper it is handed to: a store
        self._namesakes = {}
        self._index: dict[str, int] | None = None   # built later: a store by its annotation
        self.allowed = {"a", "b"}    # only read: not a store
        self.gate = Gate(Pieces())   # a Pieces made for a long-lived Gate is long-lived
    def hit(self, key):
        self._hits.touch(key, 1)
        _remember(self._dead, key)
        cache = self.__dict__.setdefault("_namesakes", {})
        cache[key] = 1            # through an alias: _namesakes is a store
        if len(self.allowed) and key in self.allowed:
            self._index = {key: 1}

class Gate:
    def __init__(self, pieces):
        self.pieces = pieces

class Pieces:
    def __init__(self):
        self._maps = {}
        self.sizes = {}           # never changed: not a store
    def read(self, key):
        maps = self._maps
        maps[key] = 1             # through an alias: a store

FINDER = Finder()

def route(state, request):
    request.state.user = 1        # Starlette's per-request state: not the AppState
    state.settings = None         # an AppState field: not a store
    kept = state._kept = {}       # a store on the state
    setattr(state, "_named", 1)
    return kept

SCHEMA = "CREATE TABLE IF NOT EXISTS answers (query TEXT)"
''',
    "app/other.py": '''
from app import sample

def touch(key):
    sample._order[key] = 1
''',
}


def test_the_scan_catches_the_patterns_and_skips_constants() -> None:
    assert sorted(scan(Tree(APP, SAMPLE))) == sorted([
        "app/sample.py:_seen", "app/sample.py:_order", "app/sample.py:_last", "app/sample.py:parsed()",
        "app/sample.py:Catalog.shared", "app/sample.py:Catalog._rows", "app/sample.py:Helper.done",
        "app/sample.py:Finder._hits", "app/sample.py:Finder._dead", "app/sample.py:Finder._namesakes",
        "app/sample.py:Finder._index", "app/sample.py:Pieces._maps", "state._kept", "state._named", "table:answers",
    ])


NEW_CACHE = "_recent = {}\n\ndef answer(account, query):\n    _recent[account] = query\n"


def test_the_deliberate_breaks_fail_with_how_to_fix_them() -> None:
    """Each break fails exactly its own check, and the message says what to do. The first is the real tree with a new
    module whose route writes a module-level dict that the manifest doesn't list."""
    files = {p.relative_to(NAS).as_posix(): read_and_parse(p)[0] for p in sorted(APP.rglob("*.py"))}
    with_new = scan(Tree(APP, {**files, "app/new_feature.py": NEW_CACHE}))
    today = {k: v for k, v in with_new.items() if k != "app/new_feature.py:_recent"}
    assert set(with_new) - set(today) == {"app/new_feature.py:_recent"}

    def member(test: str | None) -> dict[str, object]:
        return {"scope": "member", "reason": "said to be per member", **({"test": test} if test else {})}

    # (what changes, the stores found, the manifest's entries changed, the check that fails, a phrase[, the DEBT])
    breaks: list[tuple[Any, ...]] = [
        ("an unlisted module dict", with_new, {}, "unlisted", '"member-unproven"  looks member-sensitive'),
        ("an entry for a store that is gone", today, {"app/gone.py:_cache": {"scope": "server", "reason": "a cache since deleted"}},
         "stale", "app/gone.py:_cache"),
        ("a member entry naming no test", today, {"app/qbit.py:QbitClient._reads": member(None)},
         "member test", "app/qbit.py:QbitClient._reads: test=None"),
        ("a member entry naming a missing test", today,
         {"app/qbit.py:QbitClient._reads": member("tests/test_nope.py::test_nope")}, "member test", "test_nope"),
        ("member-unproven outside the debt list", today,
         {"app/qbit.py:QbitClient._read_cache": {"scope": "member-unproven", "reason": "said to leak"}},
         "debt", "app/qbit.py:QbitClient._read_cache"),
        ("a debt entry proven", today,  # a store still in DEBT after its entry was proven (day 27 paid the last)
         {"state._finished_cache": {"scope": "server", "reason": "reclassified, still in DEBT"}},
         "paid", "state._finished_cache", [*DEBT, "state._finished_cache"]),
    ]
    tests = named_tests()
    assert not [t for t in problems(today, STORES, DEBT, tests).values() if t], "the unbroken tree must pass"
    for change, found, entries, check, phrase, *debt in breaks:
        failed = {name: text for name, text in problems(found, {**STORES, **entries}, debt[0] if debt else DEBT,
                                                       tests).items() if text}
        assert list(failed) == [check], change
        assert phrase in failed[check], change
