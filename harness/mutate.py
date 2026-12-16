"""Planted bugs for the gate: small code mutations of the built app (not of its policy numbers).

Each mutant changes one thing in one file of the app package:
  compare     <  <->  <=,  >  <->  >=,  == <-> !=      (boundaries: "$250 exactly does not need approval")
  number      a numeric constant n -> n + 1 (ints) or n * 1.1 (floats)      (limits, fees, windows)
  boolean     and <-> or                                                    (combined conditions)
  negate      `if x:` -> `if not x:`                                         (branch choice)
  drop-write  a `world.call(...)` statement removed                         (a side effect forgotten)

The gate runs the examiner's checks against each mutant; a mutant is "caught" when at least one check fails.
The record of which were caught is written to runs/gate/.
"""
import ast
import os
import random
import shutil


class _Collector(ast.NodeVisitor):
    def __init__(self):
        self.sites = []

    def visit_Compare(self, node):
        for i, op in enumerate(node.ops):
            if isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Eq, ast.NotEq)):
                self.sites.append(("compare", node.lineno, node.col_offset, i))
        self.generic_visit(node)

    def visit_Constant(self, node):
        if isinstance(node.value, (int, float)) and not isinstance(node.value, bool) and node.value not in (0, 1):
            self.sites.append(("number", node.lineno, node.col_offset, 0))

    def visit_BoolOp(self, node):
        self.sites.append(("boolean", node.lineno, node.col_offset, 0))
        self.generic_visit(node)

    def visit_If(self, node):
        self.sites.append(("negate", node.lineno, node.col_offset, 0))
        self.generic_visit(node)

    def visit_Expr(self, node):
        c = node.value
        if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.func.attr == "call":
            self.sites.append(("drop-write", node.lineno, node.col_offset, 0))
        self.generic_visit(node)


SWAP = {ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt, ast.Eq: ast.NotEq, ast.NotEq: ast.Eq}


class _Mutator(ast.NodeTransformer):
    def __init__(self, site):
        self.kind, self.line, self.col, self.idx = site
        self.done = False

    def _here(self, node):
        return not self.done and getattr(node, "lineno", None) == self.line and \
            getattr(node, "col_offset", None) == self.col

    def visit_Compare(self, node):
        if self.kind == "compare" and self._here(node):
            node.ops[self.idx] = SWAP[type(node.ops[self.idx])]()
            self.done = True
        return self.generic_visit(node)

    def visit_Constant(self, node):
        if self.kind == "number" and self._here(node):
            self.done = True
            v = node.value
            return ast.copy_location(ast.Constant(v + 1 if isinstance(v, int) else v * 1.1), node)
        return node

    def visit_BoolOp(self, node):
        if self.kind == "boolean" and self._here(node):
            node.op = ast.Or() if isinstance(node.op, ast.And) else ast.And()
            self.done = True
        return self.generic_visit(node)

    def visit_If(self, node):
        if self.kind == "negate" and self._here(node):
            node.test = ast.UnaryOp(op=ast.Not(), operand=node.test)
            self.done = True
        return self.generic_visit(node)

    def visit_Expr(self, node):
        if self.kind == "drop-write" and self._here(node):
            self.done = True
            return ast.copy_location(ast.Pass(), node)
        return self.generic_visit(node)


def _app_files(pkg_dir):
    out = []
    for dp, _, fns in os.walk(pkg_dir):
        if "__pycache__" in dp or os.sep + "tests" in dp:
            continue
        out += [os.path.join(dp, f) for f in fns if f.endswith(".py") and not f.startswith("test")]
    return sorted(out)


def plan_mutants(pkg_dir, n=12, seed=7):
    """Pick up to n mutation sites spread across kinds and files. Returns [(file, site, description)]."""
    sites = []
    for fn in _app_files(pkg_dir):
        try:
            tree = ast.parse(open(fn, encoding="utf-8").read())
        except SyntaxError:
            continue
        c = _Collector()
        c.visit(tree)
        sites += [(fn, s) for s in c.sites]
    rng = random.Random(seed)
    by_kind = {}
    for fn, s in sites:
        by_kind.setdefault(s[0], []).append((fn, s))
    for v in by_kind.values():
        rng.shuffle(v)
    picked = []
    while len(picked) < n and any(by_kind.values()):
        for k in ("compare", "number", "drop-write", "negate", "boolean"):
            if by_kind.get(k) and len(picked) < n:
                picked.append(by_kind[k].pop())
    rel = lambda f: os.path.relpath(f, pkg_dir).replace("\\", "/")
    return [(fn, s, f"{s[0]} at {rel(fn)}:{s[1]}") for fn, s in picked]


def make_mutant(snap_dir, pkg_name, file_path, site, out_dir):
    """Copy the snapshot to out_dir and apply one mutation. Returns out_dir, or None if it did not apply."""
    if os.path.isdir(out_dir):
        shutil.rmtree(out_dir)
    shutil.copytree(snap_dir, out_dir, ignore=shutil.ignore_patterns("__pycache__"))
    rel = os.path.relpath(file_path, os.path.join(snap_dir, pkg_name))
    target = os.path.join(out_dir, pkg_name, rel)
    tree = ast.parse(open(target, encoding="utf-8").read())
    m = _Mutator(site)
    tree = ast.fix_missing_locations(m.visit(tree))
    if not m.done:
        return None
    with open(target, "w", encoding="utf-8") as f:
        f.write(ast.unparse(tree))
    return out_dir
