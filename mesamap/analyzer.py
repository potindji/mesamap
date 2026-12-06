"""Static analyzer for Mesa-style agent-based models.

Parses every ``.py`` file under a root folder with :mod:`ast` (no imports are
executed) and builds a semantic graph:

* nodes   - packages, modules, classes (with fields and methods), functions
            and external ``mesa`` classes that your code inherits or builds
* edges   - inherits, instantiates, calls, accesses, has, uses

Every relation carries a confidence flag: ``resolved`` (the name or type was
pinned down from imports, annotations or constructors) or ``inferred`` (a
heuristic was needed, e.g. "there is exactly one Model class, so
``self.model`` must be it").  Nothing is guessed silently.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

IGNORED_DIRS = {"__pycache__", "node_modules", "site-packages", "htmlcov"}
# Virtual environments are recognised by their marker files, not by name: "env" and "venv" are
# also plausible names for a package of your own ("env" = the environment of the model).
VENV_MARKERS = ("pyvenv.cfg", "conda-meta")
BUILTIN_TYPES = {"list", "dict", "set", "tuple", "int", "float", "str", "bool",
                 "frozenset", "bytes", "complex"}
FRAMEWORK_PREFIXES = ("mesa", "agentpy")
SKIP_BASE_TOPS = {"typing", "abc", "typing_extensions", "enum", "dataclasses"}
MANY_TYPES = {"list", "List", "set", "Set", "frozenset", "FrozenSet", "tuple", "Tuple", "Sequence",
              "MutableSequence", "Iterable", "Collection", "Deque", "deque", "AbstractSet", "MutableSet",
              "dict", "Dict", "Mapping", "MutableMapping", "DefaultDict", "defaultdict", "OrderedDict"}

# A resolved type: (kind, identifier, confidence)
#   kind is "class" (project class id), "external" (dotted name) or "builtin"
T = tuple


def worse(a: str, b: str) -> str:
    return "inferred" if "inferred" in (a, b) else "resolved"


def dotted(node: ast.AST) -> Optional[list[str]]:
    """``a.b.c`` -> ['a', 'b', 'c'] when the chain is made only of names."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return parts[::-1]
    return None


def external_role(name: str) -> Optional[str]:
    parts = name.split(".")
    if not parts[0].startswith(FRAMEWORK_PREFIXES):
        return None
    last = parts[-1]
    if last == "Model":
        return "model"
    if last == "Agent" or last.endswith("Agent"):
        return "agent"
    return None


def framework_class(name: str) -> bool:
    parts = name.split(".")
    return parts[0].startswith(FRAMEWORK_PREFIXES) and parts[-1][:1].isupper()


# --------------------------------------------------------------------------
# Pass 1: syntactic extraction (cached per file)
# --------------------------------------------------------------------------

@dataclass
class Import:
    module: str
    name: Optional[str] = None  # None -> "import module"

    def parts(self) -> list[str]:
        return [p for p in self.module.split(".") if p] + ([self.name] if self.name else [])


@dataclass
class FuncInfo:
    id: str
    name: str
    lineno: int
    end_lineno: int
    node: ast.AST
    owner: Optional[str]  # owning class id, or None for module-level functions
    decorators: list[str]
    doc: str
    sig: str
    returns: Optional[str]


@dataclass
class FieldDef:
    value: Optional[ast.expr]
    ann: Optional[ast.expr]
    method: Optional[FuncInfo]
    line: int


@dataclass
class FieldInfo:
    name: str
    via: str  # "class" or the method that first assigns it
    defs: list[FieldDef] = field(default_factory=list)


@dataclass
class ClassInfo:
    id: str
    name: str
    lineno: int
    end_lineno: int
    bases: list[ast.expr]
    doc: str
    methods: dict[str, FuncInfo] = field(default_factory=dict)
    fields: dict[str, FieldInfo] = field(default_factory=dict)
    abstract: bool = False


@dataclass
class ModuleInfo:
    name: str          # canonical dotted name (path relative to the root)
    pkgname: str       # name as Python would import it
    relpath: str
    is_init: bool
    imports: dict[str, Import] = field(default_factory=dict)
    star_imports: list[str] = field(default_factory=list)
    classes: dict[str, ClassInfo] = field(default_factory=dict)
    funcs: dict[str, FuncInfo] = field(default_factory=dict)


def _first_line(doc: Optional[str]) -> str:
    return doc.strip().splitlines()[0][:160] if doc and doc.strip() else ""


def _short(src: str, n: int = 14) -> str:
    return src if len(src) <= n else "\u2026"


def build_signature(fn: ast.AST, strip_first: bool) -> tuple[str, Optional[str]]:
    a = fn.args  # type: ignore[attr-defined]
    pos = list(a.posonlyargs) + list(a.args)
    defaults: list[Optional[ast.expr]] = [None] * (len(pos) - len(a.defaults)) + list(a.defaults)

    def one(arg: ast.arg, default: Optional[ast.expr]) -> str:
        s = arg.arg
        if arg.annotation is not None:
            s += ": " + ast.unparse(arg.annotation).strip("'\"")
        if default is not None:
            s += (" = " if arg.annotation is not None else "=") + _short(ast.unparse(default))
        return s

    parts: list[str] = []
    for i, (arg, d) in enumerate(zip(pos, defaults)):
        if i == 0 and strip_first and arg.arg in ("self", "cls"):
            continue
        parts.append(one(arg, d))
        if a.posonlyargs and i == len(a.posonlyargs) - 1:
            parts.append("/")
    if a.vararg:
        parts.append("*" + a.vararg.arg)
    elif a.kwonlyargs:
        parts.append("*")
    for arg, d in zip(a.kwonlyargs, a.kw_defaults):
        parts.append(one(arg, d))
    if a.kwarg:
        parts.append("**" + a.kwarg.arg)
    ret = fn.returns  # type: ignore[attr-defined]
    ret_s = ast.unparse(ret).strip("'\"") if ret is not None else None
    sig = f"{fn.name}({', '.join(parts)})"  # type: ignore[attr-defined]
    if ret_s:
        sig += f" -> {ret_s}"
    return sig, ret_s


def _toplevel_stmts(body: list[ast.stmt]):
    """Statements of a module, looking inside if/try/with but not defs."""
    for st in body:
        yield st
        if isinstance(st, (ast.If, ast.With, ast.AsyncWith)):
            yield from _toplevel_stmts(st.body)
            if isinstance(st, ast.If):
                yield from _toplevel_stmts(st.orelse)
        elif isinstance(st, ast.Try):
            for blk in (st.body, st.orelse, st.finalbody, *[h.body for h in st.handlers]):
                yield from _toplevel_stmts(blk)


def parse_file(path: Path, name: str, pkgname: str, relpath: str, is_init: bool) -> ModuleInfo:
    source = path.read_text(encoding="utf-8", errors="replace")
    tree = ast.parse(source, filename=str(path))
    mod = ModuleInfo(name=name, pkgname=pkgname, relpath=relpath, is_init=is_init)

    # imports (anywhere in the file, including TYPE_CHECKING blocks)
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for al in n.names:
                if al.asname:
                    mod.imports[al.asname] = Import(al.name)
                else:
                    top = al.name.split(".")[0]
                    mod.imports[top] = Import(top)
        elif isinstance(n, ast.ImportFrom):
            if n.level:
                base = pkgname.split(".")
                if not is_init:
                    base = base[:-1]
                up = n.level - 1
                base = base[: len(base) - up] if up <= len(base) else []
                target = ".".join(base + ([n.module] if n.module else []))
            else:
                target = n.module or ""
            for al in n.names:
                if al.name == "*":
                    mod.star_imports.append(target)
                else:
                    mod.imports[al.asname or al.name] = Import(target, al.name)

    def make_func(node, owner_id: Optional[str], prefix: str) -> FuncInfo:
        decos = [ast.unparse(d) for d in node.decorator_list]
        strip = owner_id is not None and "staticmethod" not in decos
        sig, ret = build_signature(node, strip)
        return FuncInfo(
            id=f"{prefix}.{node.name}" if owner_id else f"f:{name}:{node.name}",
            name=node.name, lineno=node.lineno,
            end_lineno=getattr(node, "end_lineno", node.lineno), node=node,
            owner=owner_id, decorators=decos, doc=_first_line(ast.get_docstring(node)),
            sig=sig, returns=ret)

    for st in _toplevel_stmts(tree.body):
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
            mod.funcs[st.name] = make_func(st, None, "")
        elif isinstance(st, ast.ClassDef):
            cid = f"c:{name}:{st.name}"
            ci = ClassInfo(id=cid, name=st.name, lineno=st.lineno,
                           end_lineno=getattr(st, "end_lineno", st.lineno),
                           bases=list(st.bases), doc=_first_line(ast.get_docstring(st)))
            for item in st.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    ci.methods[item.name] = make_func(item, cid, cid)
                elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                    fi = ci.fields.setdefault(item.target.id, FieldInfo(item.target.id, "class"))
                    fi.defs.append(FieldDef(item.value, item.annotation, None, item.lineno))
                elif isinstance(item, ast.Assign):
                    for tgt in item.targets:
                        if isinstance(tgt, ast.Name):
                            fi = ci.fields.setdefault(tgt.id, FieldInfo(tgt.id, "class"))
                            fi.defs.append(FieldDef(item.value, None, None, item.lineno))
            # fields assigned through self.<name> inside methods (__init__ first)
            ordered = sorted(ci.methods.values(), key=lambda f: f.name != "__init__")
            for m in ordered:
                for n in ast.walk(m.node):
                    targets: list[tuple[ast.expr, Optional[ast.expr], Optional[ast.expr]]] = []
                    if isinstance(n, ast.Assign):
                        for t in n.targets:
                            elts = t.elts if isinstance(t, (ast.Tuple, ast.List)) else [t]
                            for e in elts:
                                targets.append((e, n.value if len(elts) == 1 else None, None))
                    elif isinstance(n, ast.AnnAssign):
                        targets.append((n.target, n.value, n.annotation))
                    elif isinstance(n, ast.AugAssign):
                        continue
                    for tgt, val, ann in targets:
                        if (isinstance(tgt, ast.Attribute) and isinstance(tgt.value, ast.Name)
                                and tgt.value.id == "self"):
                            fi = ci.fields.setdefault(tgt.attr, FieldInfo(tgt.attr, m.name))
                            fi.defs.append(FieldDef(val, ann, m, n.lineno))
            ci.abstract = (
                any((dotted(b) or [""])[-1] == "ABC" for b in st.bases)
                or any(kw.arg == "metaclass" and (dotted(kw.value) or [""])[-1] == "ABCMeta" for kw in st.keywords)
                or any("abstractmethod" in d for m in ci.methods.values() for d in m.decorators))
            mod.classes[st.name] = ci
    return mod


# --------------------------------------------------------------------------
# Pass 2: resolution over the whole project
# --------------------------------------------------------------------------

class Project:
    def __init__(self, root: Path, modules: list[ModuleInfo]):
        self.root = root
        self.modules = {m.name: m for m in modules}
        self.aliases: dict[str, str] = {}
        for m in modules:
            if m.pkgname not in self.modules and m.pkgname not in self.aliases:
                self.aliases[m.pkgname] = m.name
        self.classes: dict[str, ClassInfo] = {}
        self.class_mod: dict[str, ModuleInfo] = {}
        self.funcs: dict[str, FuncInfo] = {}
        self.func_mod: dict[str, ModuleInfo] = {}
        by_name: dict[str, list[str]] = {}
        for m in modules:
            for f in m.funcs.values():
                self.funcs[f.id] = f
                self.func_mod[f.id] = m
            for c in m.classes.values():
                self.classes[c.id] = c
                self.class_mod[c.id] = m
                by_name.setdefault(c.name, []).append(c.id)
                for f in c.methods.values():
                    self.funcs[f.id] = f
                    self.func_mod[f.id] = m
        self.unique_class = {n: ids[0] for n, ids in by_name.items() if len(ids) == 1}
        self.bases: dict[str, list[tuple]] = {}
        self.field_info: dict[tuple[str, str], dict] = {}
        self._role: dict[str, str] = {}
        self._mro: dict[str, list[str]] = {}
        self._ret: dict[str, Optional[T]] = {}
        self._unique_model: Optional[str] = None
        self.sites: list[dict] = []
        self._analyze()

    # ---- name resolution -------------------------------------------------

    def _find_module(self, name: str) -> Optional[ModuleInfo]:
        if name in self.modules:
            return self.modules[name]
        if name in self.aliases:
            return self.modules[self.aliases[name]]
        if "." in name:
            hits = [m for m in self.modules if m.endswith("." + name)]
            if len(hits) == 1:
                return self.modules[hits[0]]
        return None

    def _lookup(self, full: list[str], depth: int = 0):
        for i in range(len(full), 0, -1):
            mod = self._find_module(".".join(full[:i]))
            if mod is None:
                continue
            rest = full[i:]
            if not rest:
                return ("module", mod.name, [], "resolved")
            head, tail = rest[0], rest[1:]
            if head in mod.classes:
                return ("class", mod.classes[head].id, tail, "resolved")
            if head in mod.funcs:
                return ("func", mod.funcs[head].id, tail, "resolved")
            imp = mod.imports.get(head)
            if imp and depth < 6:
                r = self._lookup(imp.parts() + tail, depth + 1)
                if r:
                    return r
            for star in mod.star_imports:
                if depth < 6:
                    r = self._lookup([p for p in star.split(".") if p] + rest, depth + 1)
                    if r and r[0] != "external":
                        return r
            return None
        return ("external", ".".join(full), [], "resolved")

    def resolve_global(self, mod: ModuleInfo, parts: list[str], fallback: bool = False):
        head, tail = parts[0], parts[1:]
        if head in mod.classes:
            return ("class", mod.classes[head].id, tail, "resolved")
        if head in mod.funcs:
            return ("func", mod.funcs[head].id, tail, "resolved")
        imp = mod.imports.get(head)
        if imp:
            return self._lookup(imp.parts() + tail)
        for star in mod.star_imports:
            r = self._lookup([p for p in star.split(".") if p] + parts)
            if r and r[0] in ("class", "func"):
                return r
        if fallback and head[:1].isupper() and head in self.unique_class:
            return ("class", self.unique_class[head], tail, "inferred")
        return None

    # ---- class model -----------------------------------------------------

    def _resolve_bases(self) -> None:
        for cid, c in self.classes.items():
            mod = self.class_mod[cid]
            out: list[tuple] = []
            for b in c.bases:
                node = b.value if isinstance(b, ast.Subscript) else b
                parts = dotted(node)
                if not parts or parts == ["object"]:
                    continue
                r = self.resolve_global(mod, parts, fallback=True)
                if r and r[0] == "class" and not r[2]:
                    out.append(("class", r[1], r[3]))
                elif r and r[0] == "external":
                    if r[1].split(".")[0] not in SKIP_BASE_TOPS:
                        out.append(("external", r[1], r[3]))
                else:
                    out.append(("unknown", ".".join(parts), "resolved"))
            self.bases[cid] = out

    def mro(self, cid: str) -> list[str]:
        if cid in self._mro:
            return self._mro[cid]
        out: list[str] = []

        def walk(c: str) -> None:
            if c in out:
                return
            out.append(c)
            for b in self.bases.get(c, []):
                if b[0] == "class":
                    walk(b[1])

        walk(cid)
        self._mro[cid] = out
        return out

    def role(self, cid: str, seen: Optional[set] = None) -> str:
        if cid in self._role:
            return self._role[cid]
        seen = seen if seen is not None else set()
        if cid in seen:
            return "other"
        seen.add(cid)
        r = "other"
        for b in self.bases.get(cid, []):
            rr = self.role(b[1], seen) if b[0] == "class" else (
                external_role(b[1]) if b[0] == "external" else None)
            if rr == "model":
                r = "model"
                break
            if rr == "agent":
                r = "agent"
        self._role[cid] = r
        return r

    def unique_model(self) -> Optional[str]:
        if self._unique_model is None:
            models = [c for c in self.classes if self.role(c) == "model"]
            self._unique_model = models[0] if len(models) == 1 else ""
        return self._unique_model or None

    def find_method(self, cid: str, name: str):
        for c in self.mro(cid):
            m = self.classes[c].methods.get(name)
            if m:
                return c, m
        return None

    def find_field(self, cid: str, name: str):
        for c in self.mro(cid):
            f = self.classes[c].fields.get(name)
            if f:
                return c, f
        return None

    # ---- types -----------------------------------------------------------

    def ann_refs(self, mod: ModuleInfo, node: ast.AST, depth: int = 0) -> list[T]:
        out: list[T] = []

        def visit(n: ast.AST) -> None:
            if isinstance(n, ast.Constant) and isinstance(n.value, str):
                if depth < 2:
                    try:
                        sub = ast.parse(n.value.strip(), mode="eval").body
                    except SyntaxError:
                        return
                    out.extend(self.ann_refs(mod, sub, depth + 1))
                return
            parts = dotted(n) if isinstance(n, (ast.Name, ast.Attribute)) else None
            if parts:
                r = self.resolve_global(mod, parts, fallback=True)
                if r and not r[2]:
                    if r[0] == "class":
                        out.append(("class", r[1], r[3]))
                    elif r[0] == "external" and framework_class(r[1]):
                        out.append(("external", r[1], r[3]))
                return
            for ch in ast.iter_child_nodes(n):
                visit(ch)

        visit(node)
        return out

    @staticmethod
    def pick(refs: list[T]) -> Optional[T]:
        for r in refs:
            if r[0] == "class":
                return r
        return refs[0] if refs else None

    def return_type(self, fid: str) -> Optional[T]:
        if fid not in self._ret:
            self._ret[fid] = None
            f = self.funcs[fid]
            ret = getattr(f.node, "returns", None)
            if ret is not None:
                self._ret[fid] = self.pick(self.ann_refs(self.func_mod[fid], ret))
        return self._ret[fid]

    def params_scope(self, mod: ModuleInfo, func: FuncInfo) -> dict:
        locs: dict[str, T] = {}
        a = func.node.args  # type: ignore[attr-defined]
        allargs = list(a.posonlyargs) + list(a.args) + list(a.kwonlyargs)
        for i, arg in enumerate(allargs):
            if i == 0 and func.owner and arg.arg in ("self", "cls"):
                continue
            if arg.annotation is not None:
                t = self.pick(self.ann_refs(mod, arg.annotation))
                if t:
                    locs[arg.arg] = t
        return {"locals": locs, "owner": func.owner}

    def field_type(self, cid: str, name: str, conf: str = "resolved") -> Optional[T]:
        ff = self.find_field(cid, name)
        if ff:
            info = self.field_info.get((ff[0], name))
            if info and info["T"]:
                t = info["T"]
                return (t[0], t[1], worse(conf, t[2]))
            return None
        if name == "model":
            um = self.unique_model()
            if um and um != cid:
                return ("class", um, "inferred")
        return None

    def infer_expr(self, mod: ModuleInfo, e: ast.AST, scope: dict) -> Optional[T]:
        if isinstance(e, ast.Name):
            if e.id in ("self", "cls") and scope.get("owner"):
                return ("class", scope["owner"], "resolved")
            return scope["locals"].get(e.id)
        if isinstance(e, ast.Constant):
            return None if e.value is None else ("builtin", type(e.value).__name__, "resolved")
        for typ, nm in ((ast.List, "list"), (ast.ListComp, "list"), (ast.Dict, "dict"),
                        (ast.DictComp, "dict"), (ast.Set, "set"), (ast.SetComp, "set"),
                        (ast.Tuple, "tuple"), (ast.JoinedStr, "str")):
            if isinstance(e, typ):
                return ("builtin", nm, "resolved")
        if isinstance(e, ast.IfExp):
            return self.infer_expr(mod, e.body, scope)
        if isinstance(e, ast.Attribute):
            t = self.infer_expr(mod, e.value, scope)
            if t and t[0] == "class":
                return self.field_type(t[1], e.attr, t[2])
            return None
        if isinstance(e, ast.Call):
            f = e.func
            parts = dotted(f)
            if parts and parts[0] not in scope["locals"] and parts[0] not in ("self", "cls"):
                if len(parts) == 1 and parts[0] in BUILTIN_TYPES:
                    return ("builtin", parts[0], "resolved")
                r = self.resolve_global(mod, parts, fallback=len(parts) == 1)
                if r:
                    kind, ident, rest, conf = r
                    if kind == "class" and not rest:
                        return ("class", ident, conf)
                    if kind == "external" and framework_class(ident):
                        return ("external", ident, conf)
                    if kind == "func" and not rest:
                        return self.return_type(ident)
            if isinstance(f, ast.Attribute):
                t = self.infer_expr(mod, f.value, scope)
                if t and t[0] == "class":
                    m = self.find_method(t[1], f.attr)
                    if m:
                        rt = self.return_type(m[1].id)
                        if rt:
                            return (rt[0], rt[1], worse(t[2], rt[2]))
        return None

    @staticmethod
    def type_label(t: Optional[T]) -> Optional[str]:
        if not t:
            return None
        return t[1].split(":")[-1].split(".")[-1] if t[0] != "builtin" else t[1]

    def _value_label(self, mod: ModuleInfo, e: ast.AST, method: Optional[FuncInfo]) -> Optional[str]:
        """Best-effort type text for values we cannot fully resolve."""
        if isinstance(e, ast.IfExp):
            return self._value_label(mod, e.body, method) or self._value_label(mod, e.orelse, method)
        if isinstance(e, ast.Name) and method is not None:
            a = method.node.args  # type: ignore[attr-defined]
            pos = list(a.posonlyargs) + list(a.args)
            defaults = [None] * (len(pos) - len(a.defaults)) + list(a.defaults)
            pairs = list(zip(pos, defaults)) + list(zip(a.kwonlyargs, a.kw_defaults))
            for arg, dflt in pairs:
                if arg.arg != e.id:
                    continue
                if arg.annotation is not None:
                    return ast.unparse(arg.annotation).strip("'\"")
                if isinstance(dflt, ast.Constant) and dflt.value is not None:
                    return type(dflt.value).__name__
        if isinstance(e, ast.Call):
            parts = dotted(e.func)
            if parts:
                r = self.resolve_global(mod, parts)
                if r and r[0] == "func" and not r[2]:
                    return self.funcs[r[1]].returns
        return None

    def _infer_fields(self) -> None:
        for sweep in range(2):
            for cid, c in self.classes.items():
                mod = self.class_mod[cid]
                for name, fi in c.fields.items():
                    key = (cid, name)
                    cur = self.field_info.get(key)
                    if cur and cur["T"] and cur["label"]:
                        continue
                    label, T_, refs = None, None, []
                    for d in fi.defs:
                        if d.ann is not None:
                            refs = self.ann_refs(mod, d.ann)
                            label = ast.unparse(d.ann).strip("'\"")
                            T_ = self.pick(refs)
                            break
                    if T_ is None:
                        for d in fi.defs:
                            if d.value is None:
                                continue
                            scope = (self.params_scope(mod, d.method) if d.method
                                     else {"locals": {}, "owner": cid})
                            t = self.infer_expr(mod, d.value, scope)
                            if t:
                                T_ = t
                                refs = [t] if t[0] == "class" else []
                                break
                    if label is None:
                        label = self.type_label(T_)
                    if label is None:
                        for d in fi.defs:
                            label = self._value_label(mod, d.value, d.method) if d.value is not None else None
                            if label:
                                break
                    self.field_info[key] = {"T": T_, "label": label, "refs": refs}

    # ---- associations (what the UML diagram draws between classes) ----------

    def _ann_mult(self, node: ast.AST) -> str:
        many = optional = False

        def visit(n: ast.AST) -> None:
            nonlocal many, optional
            if isinstance(n, ast.Constant):
                if n.value is None:
                    optional = True
                elif isinstance(n.value, str):
                    try:
                        visit(ast.parse(n.value.strip(), mode="eval").body)
                    except SyntaxError:
                        pass
            elif isinstance(n, ast.Subscript):
                base = dotted(n.value)
                last = base[-1] if base else ""
                if last in MANY_TYPES:
                    many = True
                elif last == "Optional":
                    optional = True
                visit(n.slice)
            elif isinstance(n, ast.BinOp):
                visit(n.left)
                visit(n.right)
            elif isinstance(n, (ast.Tuple, ast.List)):
                for e in n.elts:
                    visit(e)
            elif isinstance(n, (ast.Name, ast.Attribute)):
                parts = dotted(n)
                if parts and parts[-1] in MANY_TYPES:
                    many = True

        visit(node)
        return "0..*" if many else "0..1" if optional else "1"

    def _element_of(self, e: ast.AST):
        """For a collection literal or comprehension: (element expression, True); else (e, False)."""
        if isinstance(e, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return e.elt, True
        if isinstance(e, ast.DictComp):
            return e.value, True
        if isinstance(e, (ast.List, ast.Set, ast.Tuple)) and e.elts:
            return e.elts[0], True
        if isinstance(e, ast.Dict) and e.values:
            return e.values[0], True
        return e, False

    def _is_creation(self, mod: ModuleInfo, e: ast.AST) -> bool:
        if not isinstance(e, ast.Call):
            return False
        parts = dotted(e.func)
        if not parts:
            return False
        r = self.resolve_global(mod, parts, fallback=len(parts) == 1)
        return bool(r and r[0] in ("class", "external") and not r[2])

    def _infer_assocs(self) -> None:
        for cid, c in self.classes.items():
            mod = self.class_mod[cid]
            for name, fi in c.fields.items():
                info = self.field_info.setdefault((cid, name), {"T": None, "label": None, "refs": []})
                refs: list[T] = []
                mult, comp, optional, alabel = "1", False, False, None
                annotated = False
                for d in fi.defs:
                    if d.ann is not None:
                        refs = [r for r in self.ann_refs(mod, d.ann) if r[0] in ("class", "external")]
                        mult, annotated = self._ann_mult(d.ann), True
                        break
                for d in fi.defs:
                    v = d.value
                    if v is None:
                        continue
                    if isinstance(v, ast.Constant) and v.value is None:
                        optional = True
                        continue
                    scope = self.params_scope(mod, d.method) if d.method else {"locals": {}, "owner": cid}
                    elt, many = self._element_of(v)
                    t = self.infer_expr(mod, elt, scope)
                    if t and t[0] in ("class", "external"):
                        if not annotated and not refs:
                            refs, mult = [t], ("0..*" if many else "1")
                            if many and info.get("label") in (None, "list", "set", "dict", "tuple"):
                                alabel = f"{info.get('label') or 'list'}[{self.type_label(t)}]"
                        in_init = d.method is None or d.method.name == "__init__"
                        if in_init and self._is_creation(mod, elt) and any(r[1] == t[1] for r in refs):
                            comp = True
                if optional and mult == "1" and refs:
                    mult = "0..1"
                info["assoc"] = {"refs": refs, "mult": mult, "comp": comp}
                if alabel:
                    info["alabel"] = alabel

    # ---- body analysis ----------------------------------------------------

    def _analyze(self) -> None:
        self._resolve_bases()
        self._infer_fields()
        self._infer_assocs()
        for fid, f in self.funcs.items():
            _BodyVisitor(self, self.func_mod[fid], f).run()

    # ---- graph -------------------------------------------------------------

    def owner_of(self, node_id: str) -> str:
        f = self.funcs.get(node_id)
        if f is not None and f.owner:
            return f.owner
        return node_id

    def label_of(self, node_id: str) -> str:
        f = self.funcs.get(node_id)
        if f is not None:
            return f"{self.classes[f.owner].name}.{f.name}" if f.owner else f.name
        if node_id in self.classes:
            return self.classes[node_id].name
        return node_id.split(":", 1)[-1].split(".")[-1]

    def to_graph(self) -> dict:
        nodes: dict[str, dict] = {}
        pkg_nodes: dict[str, dict] = {}

        def pkg_for(relpath: str) -> Optional[str]:
            d = os.path.dirname(relpath)
            if not d:
                return None
            parts = d.split("/")
            parent = None
            for i in range(len(parts)):
                pid = "p:" + "/".join(parts[: i + 1])
                if pid not in pkg_nodes:
                    pkg_nodes[pid] = {"id": pid, "kind": "package", "label": parts[i], "parent": parent}
                parent = pid
            return parent

        def vis(name: str) -> str:
            return "-" if name.startswith("_") and not name.startswith("__") else "+"

        ext_nodes: dict[str, dict] = {}

        def ext(name: str) -> str:
            eid = "x:" + name
            if eid not in ext_nodes:
                role = external_role(name) or "external"
                ext_nodes[eid] = {"id": eid, "kind": "external", "label": name.split(".")[-1],
                                  "full": name, "role": role if role != "external" else "external",
                                  "fields": [], "methods": [], "bases": []}
            return eid

        for m in self.modules.values():
            if not m.classes and not m.funcs:
                continue
            mid = "m:" + m.name
            nodes[mid] = {"id": mid, "kind": "module", "label": os.path.basename(m.relpath),
                          "parent": pkg_for(m.relpath), "file": m.relpath}
            for c in m.classes.values():
                bases = []
                for b in self.bases[c.id]:
                    if b[0] == "class":
                        bases.append({"label": self.classes[b[1]].name, "target": b[1]})
                    elif b[0] == "external":
                        bases.append({"label": b[1], "target": ext(b[1])})
                    else:
                        bases.append({"label": b[1], "target": None})
                fields = []
                for name, fi in c.fields.items():
                    info = self.field_info.get((c.id, name), {})
                    fields.append({"id": f"{c.id}#{name}", "name": name, "type": info.get("alabel") or info.get("label"),
                                   "line": fi.defs[0].line, "via": fi.via, "vis": vis(name)})
                methods = [{"id": f.id, "name": f.name, "sig": f.sig, "returns": f.returns,
                            "line": f.lineno, "end_line": f.end_lineno, "decorators": f.decorators,
                            "doc": f.doc, "vis": vis(f.name),
                            "entry": f.name in ("step", "run_model")} for f in c.methods.values()]
                nodes[c.id] = {"id": c.id, "kind": "class", "label": c.name, "parent": mid,
                               "role": self.role(c.id), "abstract": c.abstract, "file": m.relpath, "line": c.lineno,
                               "end_line": c.end_lineno, "module": m.name, "doc": c.doc,
                               "bases": bases, "fields": fields, "methods": methods}
            for f in m.funcs.values():
                nodes[f.id] = {"id": f.id, "kind": "function", "label": f.name, "sig": f.sig,
                               "parent": mid, "file": m.relpath, "line": f.lineno,
                               "end_line": f.end_lineno, "doc": f.doc, "role": "function",
                               "fields": [], "methods": [], "bases": []}

        # ---- relations (aggregated per owner pair and kind)
        agg: dict[tuple, list[dict]] = {}

        def add(kind: str, src: str, tgt: str, site: dict) -> None:
            if src == tgt or src not in nodes or (tgt not in nodes and not tgt.startswith("x:")):
                return
            lst = agg.setdefault((kind, src, tgt), [])
            if site not in lst:
                lst.append(site)

        for cid, c in self.classes.items():
            relpath = self.class_mod[cid].relpath
            for b in self.bases[cid]:
                if b[0] == "class":
                    add("inherits", cid, b[1], {"frm": c.name, "to": self.classes[b[1]].name,
                                                "line": c.lineno, "file": relpath, "conf": b[2],
                                                "sid": cid, "tid": b[1]})
                elif b[0] == "external":
                    eid = ext(b[1])
                    add("inherits", cid, eid, {"frm": c.name, "to": b[1], "line": c.lineno,
                                               "file": relpath, "conf": "resolved",
                                               "sid": cid, "tid": eid})
            for name, fi in c.fields.items():
                for r in self.field_info.get((cid, name), {}).get("refs", []):
                    if r[0] == "class":
                        add("has", cid, r[1], {"frm": f"{c.name}.{name}", "to": self.classes[r[1]].name,
                                               "line": fi.defs[0].line, "file": relpath, "conf": r[2],
                                               "sid": f"{cid}#{name}", "tid": r[1]})
            for f in c.methods.values():
                a = f.node.args  # type: ignore[attr-defined]
                anns = [(x.arg, x.annotation) for x in list(a.posonlyargs) + list(a.args) + list(a.kwonlyargs)
                        if x.annotation is not None]
                if getattr(f.node, "returns", None) is not None:
                    anns.append(("return", f.node.returns))  # type: ignore[attr-defined]
                for pname, ann in anns:
                    for r in self.ann_refs(self.class_mod[cid], ann):
                        if r[0] == "class":
                            add("uses", cid, r[1], {"frm": f"{c.name}.{f.name}({pname})",
                                                    "to": self.classes[r[1]].name, "line": f.lineno,
                                                    "file": relpath, "conf": r[2],
                                                    "sid": f.id, "tid": r[1]})

        intra: list[dict] = []

        def target_member(s: dict) -> str:
            t = s["tgt"]
            if s["kind"] == "accesses":
                return f"{t}#{s['member']}"
            if s["kind"] == "instantiates" and t in self.classes:
                m = self.find_method(t, "__init__")
                return m[1].id if m else t
            return t

        for s in self.sites:
            src_owner = self.owner_of(s["src"])
            tgt = s["tgt"]
            tgt_owner = self.owner_of(tgt) if not tgt.startswith("x:") else tgt
            if tgt.startswith("x:"):
                ext(tgt[2:])
            to = self.label_of(tgt) + (f".{s['member']}" if s.get("member") else "")
            site = {"frm": self.label_of(s["src"]), "to": to, "line": s["line"],
                    "file": self.class_mod[src_owner].relpath if src_owner in self.class_mod
                    else self.func_mod[s["src"]].relpath,
                    "conf": s["conf"], "write": bool(s.get("write")),
                    "sid": s["src"], "tid": target_member(s)}
            if src_owner == tgt_owner or s.get("own"):
                # relations inside one class: only meaningful at method level
                site = dict(site, kind=s["kind"])
                if site not in intra:
                    intra.append(site)
                continue
            add(s["kind"], src_owner, tgt_owner, site)

        edges = []
        for (kind, src, tgt), sites in sorted(agg.items()):
            conf = "resolved" if any(x["conf"] == "resolved" for x in sites) else "inferred"
            edges.append({"id": f"e:{kind}:{src}>{tgt}", "source": src, "target": tgt, "kind": kind,
                          "weight": len(sites), "confidence": conf, "sites": sites})

        assocs: dict[str, dict] = {}
        for cid, c in self.classes.items():
            for name, fi in c.fields.items():
                a = self.field_info.get((cid, name), {}).get("assoc")
                for r in (a or {}).get("refs", []):
                    tgt = r[1] if r[0] == "class" else ext(r[1])
                    aid = f"a:{cid}#{name}>{tgt}"
                    assocs[aid] = {"id": aid, "src": cid, "tgt": tgt, "role": name, "mult": a["mult"],
                                   "comp": a["comp"], "conf": r[2], "file": self.class_mod[cid].relpath,
                                   "line": fi.defs[0].line, "fid": f"{cid}#{name}"}

        # prune empty packages is unnecessary: packages are only created for kept modules
        out_nodes = (list(pkg_nodes.values()) + [n for n in nodes.values() if n["kind"] == "module"]
                     + [n for n in nodes.values() if n["kind"] in ("class", "function")]
                     + list(ext_nodes.values()))
        return {"nodes": [{"data": n} for n in out_nodes], "edges": [{"data": e} for e in edges],
                "intra": intra, "assocs": list(assocs.values())}


class _BodyVisitor(ast.NodeVisitor):
    def __init__(self, proj: Project, mod: ModuleInfo, func: FuncInfo):
        self.p, self.mod, self.func = proj, mod, func
        self.owner = func.owner
        self.scope = proj.params_scope(mod, func)

    def run(self) -> None:
        for st in self.func.node.body:  # type: ignore[attr-defined]
            self.visit(st)

    def add(self, kind: str, target: str, node: ast.AST, conf: str = "resolved",
            member: Optional[str] = None, write: bool = False, own: bool = False) -> None:
        self.p.sites.append({"kind": kind, "src": self.func.id, "tgt": target, "member": member,
                             "line": getattr(node, "lineno", self.func.lineno), "conf": conf,
                             "write": write, "own": own})

    def _bind(self, target: ast.AST, t: Optional[T]) -> None:
        if isinstance(target, ast.Name):
            if t:
                self.scope["locals"][target.id] = t
            else:
                self.scope["locals"].pop(target.id, None)
        else:
            self.visit(target)

    def visit_Assign(self, node: ast.Assign) -> None:
        self.visit(node.value)
        t = self.p.infer_expr(self.mod, node.value, self.scope)
        for tgt in node.targets:
            self._bind(tgt, t if len(node.targets) == 1 else None)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self.visit(node.value)
        t = self.p.pick(self.p.ann_refs(self.mod, node.annotation))
        if t is None and node.value is not None:
            t = self.p.infer_expr(self.mod, node.value, self.scope)
        self._bind(node.target, t)

    def visit_For(self, node: ast.For) -> None:
        self.visit(node.iter)
        for n in ast.walk(node.target):
            if isinstance(n, ast.Name):
                self.scope["locals"].pop(n.id, None)
        for st in node.body + node.orelse:
            self.visit(st)

    def visit_Call(self, node: ast.Call) -> None:
        self._call(node)
        self.generic_visit(node)

    def _call(self, node: ast.Call) -> None:
        p, f = self.p, node.func
        parts = dotted(f)
        if parts and parts[0] not in self.scope["locals"] and parts[0] not in ("self", "cls", "super"):
            r = p.resolve_global(self.mod, parts, fallback=len(parts) == 1)
            if r:
                kind, ident, rest, conf = r
                if kind == "class" and not rest:
                    self.add("instantiates", ident, node, conf)
                elif kind == "class" and len(rest) == 1:
                    m = p.find_method(ident, rest[0])
                    if m:
                        self.add("calls", m[1].id, node, conf)
                elif kind == "func" and not rest:
                    self.add("calls", ident, node, conf)
                elif kind == "external" and framework_class(ident):
                    self.add("instantiates", "x:" + ident, node, conf)
            return
        if isinstance(f, ast.Attribute):
            obj = f.value
            if (isinstance(obj, ast.Call) and isinstance(obj.func, ast.Name)
                    and obj.func.id == "super" and self.owner):
                for c in p.mro(self.owner)[1:]:
                    m = p.classes[c].methods.get(f.attr)
                    if m:
                        self.add("calls", m.id, node)
                        break
                return
            t = p.infer_expr(self.mod, obj, self.scope)
            if t and t[0] == "class":
                m = p.find_method(t[1], f.attr)
                if m:
                    self.add("calls", m[1].id, node, t[2])

    def visit_Attribute(self, node: ast.Attribute) -> None:
        t = self.p.infer_expr(self.mod, node.value, self.scope)
        if t and t[0] == "class":
            ff = self.p.find_field(t[1], node.attr)
            if ff:
                self.add("accesses", ff[0], node, t[2], member=node.attr,
                         write=isinstance(node.ctx, (ast.Store, ast.Del)),
                         own=(t[1] == self.owner))
        self.generic_visit(node)


# --------------------------------------------------------------------------
# Incremental wrapper used by the CLI / server
# --------------------------------------------------------------------------

class Analyzer:
    def __init__(self, root: str | Path, exclude: tuple[str, ...] = ()):
        self.root = Path(root).resolve()
        self.exclude = set(exclude)
        self._cache: dict[Path, tuple] = {}
        self._errors: dict[Path, str] = {}
        self._last_sig: Optional[dict] = None
        self._hashes: dict[str, str] = {}
        self._graph_hash = ""
        self.graph: dict = {"nodes": [], "edges": [], "errors": [], "stats": {}}
        self.locations: dict[str, tuple[str, int, int]] = {}

    def scan(self) -> dict[Path, tuple[int, int]]:
        files: dict[Path, tuple[int, int]] = {}
        skip = IGNORED_DIRS | self.exclude
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in skip and not d.startswith(".") and not d.endswith(".egg-info")
                and not any((Path(dirpath) / d / m).exists() for m in VENV_MARKERS))
            for fn in filenames:
                if fn.endswith(".py"):
                    p = Path(dirpath) / fn
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    files[p] = (st.st_mtime_ns, st.st_size)
        return files

    def _names(self, files) -> dict[Path, tuple[str, str, bool]]:
        out: dict[Path, tuple[str, str, bool]] = {}
        taken: set[str] = set()
        for p in sorted(files):
            rel = p.relative_to(self.root)
            parts = list(rel.with_suffix("").parts)
            is_init = parts[-1] == "__init__"
            if is_init:
                parts = parts[:-1]
            name = ".".join(parts) or self.root.name
            while name in taken:
                name += "_"
            taken.add(name)
            d, pk = p.parent, []
            while (d / "__init__.py").exists() and d != d.parent:
                pk.insert(0, d.name)
                d = d.parent
            npk = pk + ([] if is_init else [p.stem])
            out[p] = (name, ".".join(npk) or p.stem, is_init)
        return out

    def refresh(self, force: bool = False) -> tuple[bool, list[str]]:
        """Re-scan the folder. Returns (graph_changed, changed_node_ids)."""
        files = self.scan()
        if not force and files == self._last_sig:
            return False, []
        self._last_sig = files
        names = self._names(files)
        modules: list[ModuleInfo] = []
        for p, sig in files.items():
            key = (sig, names[p])
            cached = self._cache.get(p)
            mod = None
            if cached and cached[0] == key:
                mod = cached[1]
            else:
                rel = p.relative_to(self.root).as_posix()
                try:
                    mod = parse_file(p, names[p][0], names[p][1], rel, names[p][2])
                    self._cache[p] = (key, mod)
                    self._errors.pop(p, None)
                except SyntaxError as e:
                    self._errors[p] = f"{rel}:{e.lineno}: {e.msg}"
                    mod = cached[1] if cached else None
                except (OSError, ValueError) as e:
                    self._errors[p] = f"{rel}: {e}"
                    mod = cached[1] if cached else None
            if mod:
                modules.append(mod)
        for gone in set(self._cache) - set(files):
            self._cache.pop(gone, None)
            self._errors.pop(gone, None)

        graph = Project(self.root, modules).to_graph()
        graph["root"] = self.root.as_posix()
        graph["errors"] = sorted(self._errors.values())
        cls = [n["data"] for n in graph["nodes"] if n["data"]["kind"] == "class"]
        graph["stats"] = {
            "files": len(files), "classes": len(cls),
            "methods": sum(len(c["methods"]) for c in cls),
            "functions": sum(1 for n in graph["nodes"] if n["data"]["kind"] == "function"),
            "relations": len(graph["edges"]),
            "inferred": sum(1 for e in graph["edges"] if e["data"]["confidence"] == "inferred"),
        }
        ghash = hashlib.md5(json.dumps(graph, sort_keys=True, default=str).encode()).hexdigest()
        if ghash == self._graph_hash and not force:
            return False, []
        self._graph_hash = ghash

        hashes = {n["data"]["id"]: hashlib.md5(json.dumps(n["data"], sort_keys=True).encode()).hexdigest()
                  for n in graph["nodes"]}
        changed = [i for i, h in hashes.items() if self._hashes.get(i) != h] if self._hashes else []
        self._hashes = hashes
        self.graph = graph
        self.graph["generated_at"] = time.time()
        self._index_locations()
        return True, changed

    def _index_locations(self) -> None:
        loc: dict[str, tuple[str, int, int]] = {}
        for n in self.graph["nodes"]:
            d = n["data"]
            if d["kind"] in ("class", "function"):
                loc[d["id"]] = (d["file"], d["line"], d["end_line"])
                for m in d["methods"]:
                    loc[m["id"]] = (d["file"], m["line"], m["end_line"])
            elif d["kind"] == "module":
                loc[d["id"]] = (d["file"], 1, 400)
        self.locations = loc

    def source_of(self, node_id: str, limit: int = 400) -> Optional[dict]:
        loc = self.locations.get(node_id)
        if not loc:
            return None
        rel, start, end = loc
        path = (self.root / rel).resolve()
        if not path.is_relative_to(self.root):
            return None
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return None
        end = min(end, start + limit - 1)
        return {"file": rel, "start": start, "end": end, "code": "\n".join(lines[start - 1:end])}
