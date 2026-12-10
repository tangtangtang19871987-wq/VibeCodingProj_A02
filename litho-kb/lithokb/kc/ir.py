"""The knowledge IR as one dependency graph, with truth maintenance.

Every element of computable knowledge is a typed node, every dependency a typed edge:

  node kinds   source   a cited span of a source document (path, lines, quote, the sha it was verified against)
               object   a knowledge object (law, value, effect, constraint, rule) with its review status
               symbol   a vocabulary entry (quantity / operator) of the registry
               fact     a derived fact: computed from laws (derivative signs), closure (transitive, inverse…) or
                        rules; its proof names the facts and objects it rests on
  edge kinds   supports     source → object          (verbatim evidence)
               defines      object → symbol           (the left side of a law)
               uses         object → symbol           (inputs, arguments, the constrained symbol)
               asserts      object → fact             (a stated effect is a fact)
               derives      fact|object → fact        (premises and supporting objects of a derived fact)
               contradicts  object|fact ↔ fact        (stated vs computed, asserted vs denied)

Because the graph is explicit, three questions become graph queries instead of model calls:

  why(node)      the derivation of a node down to its sources (upstream closure, as a tree)
  impact(node)   everything that rests on a node (downstream closure): what a rejection, a source change or
                 a vocabulary change would invalidate
  stale()        truth maintenance: an object whose evidence was verified against an older version of its
                 source is stale; every fact that rests on it is stale with it. Derived facts are never stored,
                 so recomputation after a change is exact — only stored decisions (approvals) need re-review.

The graph exports to Mermaid (for a node's derivation) and to JSON (nodes, edges) for other tools.
"""
from __future__ import annotations

from collections import defaultdict, deque

from .. import sources as S
from ..store import KB
from .engine import Engine


def _src_id(e: dict) -> str:
    return f"src:{e.get('path')}#L{e.get('found_lines') or e.get('lines')}"


class IRGraph:
    def __init__(self):
        self.nodes: dict[str, dict] = {}
        self.out: dict[str, list] = defaultdict(list)   # node → [(edge type, node)]
        self.inn: dict[str, list] = defaultdict(list)

    def node(self, nid: str, **attrs) -> str:
        cur = self.nodes.setdefault(nid, {"id": nid})
        cur.update({k: v for k, v in attrs.items() if v is not None})
        return nid

    def edge(self, a: str, typ: str, b: str):
        if (typ, b) not in self.out[a]:
            self.out[a].append((typ, b))
            self.inn[b].append((typ, a))

    # ------------------------------------------------------------------ queries
    def resolve(self, ref: str) -> str | None:
        """'law-1c1e…', 'obj:law-1c1e…', 'NA', 'sym:NA', 'trade_off(R, DOF, NA)', 'fact:…' → node id."""
        for cand in (ref, f"obj:{ref}", f"sym:{ref}", f"fact:{ref}"):
            if cand in self.nodes:
                return cand
        return None

    def why(self, nid: str, depth: int = 8) -> dict:
        """Upstream derivation tree (what this node rests on), cut at `depth`; shared sub-trees are shown once."""
        seen = set()

        def walk(x, d):
            n = {**self.nodes[x]}
            if x in seen:
                n["ref"] = True
                return n
            seen.add(x)
            if d > 0:
                kids = [(t, y) for t, y in self.inn[x] if t in ("supports", "asserts", "derives")]
                if kids:
                    n["because"] = [{"edge": t, **walk(y, d - 1)} for t, y in kids]
            return n
        return walk(nid, depth)

    def impact(self, nid: str) -> dict:
        """Downstream closure: everything that rests on `nid`, grouped by node kind."""
        out, q, seen = defaultdict(list), deque([nid]), {nid}
        if self.nodes[nid]["kind"] == "symbol":  # a vocabulary change reaches every object that uses the symbol
            for t, y in self.inn[nid]:
                if t in ("uses", "defines") and y not in seen:
                    seen.add(y)
                    out["object"].append(y)
                    q.append(y)
        while q:
            x = q.popleft()
            for t, y in self.out[x]:
                if t in ("supports", "asserts", "derives") and y not in seen:
                    seen.add(y)
                    out[self.nodes[y]["kind"]].append(y)
                    q.append(y)
        # symbols are not traversed transitively: a change of one law does not touch every other user of R
        return {k: sorted(v) for k, v in out.items()}

    def to_json(self) -> dict:
        return {"nodes": list(self.nodes.values()),
                "edges": [{"from": a, "type": t, "to": b} for a, es in self.out.items() for t, b in es]}

    def mermaid(self, nid: str, depth: int = 6) -> str:
        """The derivation of one node as a Mermaid flowchart (sources at the top, the node at the bottom)."""
        lines, ids, seen = ["flowchart TD"], {}, set()

        def mid(x):
            if x not in ids:
                ids[x] = f"n{len(ids)}"
                n = self.nodes[x]
                label = (n.get("label") or x).replace('"', "'")[:70]
                shape = {"source": '[("{}")]', "object": '["{}"]', "fact": '(["{}"])', "symbol": '{{"{}"}}'}
                lines.append(f"  {ids[x]}{shape.get(n['kind'], '[\"{}\"]').format(label)}")
            return ids[x]

        def walk(x, d):
            if x in seen or d < 0:
                return
            seen.add(x)
            for t, y in self.inn[x]:
                if t in ("supports", "asserts", "derives"):
                    lines.append(f"  {mid(y)} -->|{t}| {mid(x)}")
                    walk(y, d - 1)
        mid(nid)
        walk(nid, depth)
        for a, es in self.out.items():
            for t, b in es:
                if t == "contradicts" and a in ids and b in ids:
                    lines.append(f"  {ids[a]} -.-x|contradicts| {ids[b]}")
        return "\n".join(lines)


def build(kb: KB, include_proposed: bool = False, engine: Engine | None = None) -> IRGraph:
    e = engine or Engine(kb, include_proposed=include_proposed)
    g = IRGraph()
    meta = S.meta_ro(kb)
    # symbols
    for name, spec in e.reg.symbols.items():
        g.node(f"sym:{name}", kind="symbol", label=f"{name} ({spec['kind']})", symbol_kind=spec["kind"])
    for name in e.reg.operators:
        g.node(f"sym:{name}", kind="symbol", label=f"{name} (operator)", symbol_kind="operator")
    # objects and their evidence
    for oid, o in e.objects.items():
        on = g.node(f"obj:{oid}", kind="object", object_kind=o["kind"], status=o.get("status"),
                    label=_label(o), agreement=o.get("agreement"))
        for ev in o.get("evidence") or []:
            sid = g.node(_src_id(ev), kind="source", path=ev.get("path"), lines=ev.get("found_lines") or ev.get("lines"),
                         quote=(ev.get("quote") or "")[:160], check=ev.get("check"), verified_sha=ev.get("sha"),
                         current_sha=(meta.get(ev.get("path")) or {}).get("sha256"),
                         label=f"{ev.get('path')}:{ev.get('found_lines') or ev.get('lines')}")
            g.edge(sid, "supports", on)
        if o["kind"] == "law":
            g.edge(on, "defines", f"sym:{o['defines']}")
            for s in o.get("inputs", []) + o.get("operators", []):
                if f"sym:{s}" in g.nodes:
                    g.edge(on, "uses", f"sym:{s}")
        elif o["kind"] in ("value", "constraint") and f"sym:{o.get('symbol')}" in g.nodes:
            g.edge(on, "uses", f"sym:{o['symbol']}")
        elif o["kind"] == "effect":
            for a in o.get("args", []):
                if f"sym:{a}" in g.nodes:
                    g.edge(on, "uses", f"sym:{a}")
    # facts: stated, computed from laws, closure and rules — with their proofs
    fb = e.factbase()
    from . import rules as RU
    res = RU.run(fb, e.rules())
    for f in fb.facts:
        fid = g.node(f"fact:{f.id}", kind="fact", label=f.id, scope=f.scope or None,
                     by=(f.proof or {}).get("rule") or ("stated" if f.support else None),
                     derivative=(f.proof or {}).get("derivative"))
        if not f.proof:  # a stated effect (possibly also computed from a law: the two facts were merged)
            for oid in f.support:
                if f"obj:{oid}" in g.nodes:
                    g.edge(f"obj:{oid}", "derives" if e.objects[oid]["kind"] == "law" else "asserts", fid)
            continue
        for p in f.proof.get("premises", []):
            if f"fact:{p}" in g.nodes or any(x.id == p for x in fb.facts):
                g.node(f"fact:{p}", kind="fact", label=p)
                g.edge(f"fact:{p}", "derives", fid)
        if f.proof.get("rule") == "law-derivative":
            for oid in f.proof.get("laws", []):
                g.edge(f"obj:{oid}", "derives", fid)
    for c in e.consistency()["contradict"]:
        a, b = f"obj:{c['stated']}", f"fact:{c['computed']}"
        if a in g.nodes and b in g.nodes:
            g.edge(a, "contradicts", b)
            g.edge(b, "contradicts", a)
    g.blocked = res["blocked"]
    g.pending = res["pending"]
    return g


def bridges(objects: list[dict]) -> list[dict]:
    """Possible conflations from the structure of the law graph alone (no domain knowledge).

    Laws are connected when they share a symbol. A symbol whose removal splits the laws that use it into
    groups that share nothing else — and whose groups come from different sources — is a *bridge*: either one
    concept that genuinely links two topics, or two concepts merged under one name. Observed: `ell` was both a
    MOSFET channel length and an interconnect length (the engine then derived "longer reduces leakage but
    increases delay"); `R` was both the resolution limit and a regularisation term. Same dimension, so dimension
    inference cannot see it; the graph can. Bridges are warnings for review, never rejections."""
    laws = [o for o in objects if o["kind"] == "law" and o.get("status") != "rejected"]
    uses = {o["id"]: set([o["defines"]] + list(o.get("inputs", []))) for o in laws}
    src = {o["id"]: {e.get("path") for e in o.get("evidence", [])} for o in laws}
    out = []
    for sym in sorted({s for u in uses.values() for s in u}):
        group = [lid for lid, u in uses.items() if sym in u]
        if len(group) < 2:
            continue
        # connected components of the group's laws when `sym` is ignored
        comp, parent = {}, {lid: lid for lid in group}

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                if (uses[a] & uses[b]) - {sym}:
                    parent[find(a)] = find(b)
        for lid in group:
            comp.setdefault(find(lid), []).append(lid)
        if len(comp) < 2:
            continue
        parts = list(comp.values())
        srcs = [set().union(*(src[x] for x in p)) for p in parts]
        if all(not (srcs[i] & srcs[j]) for i in range(len(parts)) for j in range(i + 1, len(parts))):
            out.append({"symbol": sym, "groups": [[next(o.get("canonical") for o in laws if o["id"] == x) for x in p]
                                                  for p in parts], "sources": [sorted(x) for x in srcs]})
    return out


def stale(kb: KB, g: IRGraph | None = None, include_proposed: bool = True) -> dict:
    """Truth maintenance after source changes: objects verified against an older source version, and every
    derived fact that rests on them."""
    g = g or build(kb, include_proposed=include_proposed)
    changed = [n for n in g.nodes.values() if n["kind"] == "source" and n.get("verified_sha")
               and n.get("current_sha") and n["verified_sha"] != n["current_sha"]]
    objs, facts = set(), set()
    for s in changed:
        imp = g.impact(s["id"])
        objs |= set(imp.get("object", []))
        facts |= set(imp.get("fact", []))
    return {"changed_sources": sorted({s["path"] for s in changed}), "stale_objects": sorted(objs),
            "stale_facts": sorted(facts)}


def _label(o: dict) -> str:
    if o["kind"] == "value":
        return f"{o['symbol']} = {o['value']:g} {o.get('unit', '')}".strip()
    if o["kind"] == "effect":
        return ("not " if o.get("negated") else "") + f"{o['predicate']}({', '.join(o['args'])})"
    if o["kind"] == "rule":
        return f"rule {o.get('name') or o['id']}"
    return f"{o.get('canonical') or o.get('expr')} {o.get('unit', '')}".strip()


__all__ = ["IRGraph", "build", "stale", "bridges"]
