"""The computation registry: the typed vocabulary every computable knowledge object must use.

  kinds       quantity kinds with a physical dimension and assumptions (positive, range)
  units       unit → (factor to SI, dimension)
  symbols     global quantities (name, kind, aliases in Chinese and English) — expressions use these names
  operators   opaque functions with typed signatures (Image: field → intensity); dataflow edges
  predicates  relation types with argument types and reasoning properties (transitive, symmetric, inverse,
              sign for monotone effects)
  objectives  which direction is "better" for a quantity (minimise R, maximise DOF) — used to compute trade-offs

A domain-independent core (registry_core.json) is merged with a domain pack (packs/<name>.json, shipped or
induced from the corpus by kc/induce.py) and with the knowledge base's own compute/registry.json. New
symbols and operators enter only through validated additions (kind must exist; the name and every alias must
not collide with an existing symbol's name or alias — the "is there already an equivalent?" check), so the
vocabulary grows under control instead of the model inventing fields.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from ..store import KB, atomic_write
from .expr import Dim, ExprError

_CORE = Path(__file__).with_name("registry_core.json")
_PACKS = Path(__file__).with_name("packs")
SECTIONS = ("kinds", "units", "symbols", "operators", "predicates", "objectives", "scope_keys")
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,40}$")


def _path(kb: KB) -> Path:
    return kb.root / "compute" / "registry.json"


def _alias_key(s: str) -> str:
    return re.sub(r"[\s_\-]+", "", str(s)).lower()


class Registry:
    def __init__(self, data: dict):
        self.data = data
        self._dims = {k: Dim.parse(v.get("dim", "*")) for k, v in data["kinds"].items()}
        self.alias_index: dict[str, str] = {}
        for name, s in data["symbols"].items():
            for a in [name] + list(s.get("aliases", [])):
                self.alias_index.setdefault(_alias_key(a), name)

    # ------------------------------------------------------------------ loading
    @classmethod
    def load(cls, kb: KB | None = None, pack: str | None = None) -> "Registry":
        """core (domain-independent: kinds, units, predicates, scope keys) + a domain pack (symbols, operators,
        objectives, extra kinds) + the knowledge base's own additions. The pack is named by `kc.pack` in the
        configuration ("lithography" by default; "core" for none); a pack in <kb>/compute/packs/ (for example an
        induced one) takes precedence over a shipped pack of the same name."""
        data = json.loads(_CORE.read_text("utf-8"))
        name = pack or ((kb.config.get("kc", {}) if kb is not None else {}).get("pack") or "lithography")
        if name not in ("core", "none"):
            p = (kb.root / "compute" / "packs" / f"{name}.json") if kb is not None else None
            if p is None or not p.exists():
                p = _PACKS / f"{name}.json"
            if p.exists():
                pk = json.loads(p.read_text("utf-8"))
                for sec in SECTIONS:
                    data[sec] = {**data.get(sec, {}), **(pk.get(sec) or {})}
                data["pack"] = name
        if kb is not None and _path(kb).exists():
            try:
                own = json.loads(_path(kb).read_text("utf-8"))
                for sec in SECTIONS:
                    data[sec] = {**data.get(sec, {}), **(own.get(sec) or {})}
            except (OSError, ValueError):
                pass
        return cls(data)

    def fingerprint(self) -> str:
        return hashlib.sha256(json.dumps(self.data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]

    # ------------------------------------------------------------------ lookups
    @property
    def symbols(self):
        return self.data["symbols"]

    @property
    def operators(self):
        return self.data["operators"]

    @property
    def predicates(self):
        return self.data["predicates"]

    @property
    def objectives(self):
        return self.data.get("objectives", {})

    def kind(self, symbol: str) -> dict:
        s = self.symbols.get(symbol)
        if s is None:
            raise ExprError(f"unknown symbol {symbol!r}")
        return self.data["kinds"][s["kind"]]

    def dim_of(self, symbol: str) -> Dim:
        s = self.symbols.get(symbol)
        if s is None:
            raise ExprError(f"unknown symbol {symbol!r} (use a registry symbol or declare it under new_symbols)")
        return self._dims[s["kind"]]

    def kind_dim(self, kind: str) -> Dim:
        if kind not in self._dims:
            raise ExprError(f"unknown kind {kind!r}")
        return self._dims[kind]

    def op_sig(self, name: str):
        op = self.operators.get(name)
        if op is None:
            return None
        return [self.kind_dim(k) for k in op["inputs"]], self.kind_dim(op["output"])

    def unit(self, u: str):
        """(factor to SI, Dim) for a unit string; '' means dimensionless."""
        u = str(u if u not in (None, "") else "1").strip().replace("²", "^2")
        if u not in self.data["units"]:
            raise ExprError(f"unknown unit {u!r}")
        f, d = self.data["units"][u]
        return float(f), Dim.parse(d)

    def scope_key(self, key: str) -> str:
        """Canonical scope key: {"source": "EUV"} and {"technology": "EUV"} must be the SAME scope key —
        otherwise the two scopes look compatible with each other's opposites (observed: a {source: EUV}
        wavelength would have been used in an ArF calculation)."""
        k = _alias_key(key)
        for canon, aliases in (self.data.get("scope_keys") or {}).items():
            if k == _alias_key(canon) or k in {_alias_key(a) for a in aliases}:
                return canon
        return str(key).strip().lower().replace(" ", "_")

    def resolve(self, text: str) -> str | None:
        """A name or alias (any language) → symbol name."""
        return self.alias_index.get(_alias_key(text))

    def mentions(self, text: str) -> list[str]:
        """Symbols whose name (≥ 2 chars) or alias occurs in free text (questions)."""
        t = (text or "").lower()
        out = []
        for name, s in self.symbols.items():
            cands = [a for a in [name] + list(s.get("aliases", [])) if len(a) >= 2]
            for a in cands:
                al = a.lower()
                if re.fullmatch(r"[a-z0-9_]+", al):
                    if re.search(rf"(?<![a-z0-9_]){re.escape(al)}(?![a-z0-9_])", t):
                        out.append(name)
                        break
                elif al in t:
                    out.append(name)
                    break
        return out

    def assumptions(self, symbol: str) -> dict:
        k = self.kind(symbol)
        out = {"real": True}
        if k.get("positive"):
            out["positive"] = True
        return out

    def is_quantity(self, name: str) -> bool:
        return name in self.symbols

    # ------------------------------------------------------------------ controlled growth
    def check_new_symbol(self, name: str, spec: dict) -> list[str]:
        """Errors that keep a proposed symbol out of the vocabulary (empty = acceptable)."""
        errs = []
        if not _NAME.match(name or ""):
            errs.append(f"symbol name {name!r} must be an identifier (letters, digits, underscore)")
        if spec.get("kind") not in self.data["kinds"]:
            errs.append(f"symbol {name!r}: kind {spec.get('kind')!r} is not one of {sorted(self.data['kinds'])}")
        for a in [name] + list(spec.get("aliases", [])):
            hit = self.alias_index.get(_alias_key(a))
            if hit and hit != name:
                errs.append(f"symbol {name!r}: {a!r} already names {hit!r} — use {hit!r} instead of a new symbol")
        if name in self.operators or name in self.predicates:
            errs.append(f"symbol {name!r} collides with an operator or predicate name")
        return errs

    def check_new_operator(self, name: str, spec: dict) -> list[str]:
        errs = []
        if not _NAME.match(name or "") or not name[:1].isupper():
            errs.append(f"operator {name!r} must be an identifier starting with an upper-case letter")
        for k in list(spec.get("inputs", [])) + [spec.get("output")]:
            if k not in self.data["kinds"]:
                errs.append(f"operator {name!r}: unknown kind {k!r}")
        if name in self.symbols:
            errs.append(f"operator {name!r} collides with a symbol")
        return errs

    def with_additions(self, symbols: dict | None = None, operators: dict | None = None) -> "Registry":
        data = json.loads(json.dumps(self.data))
        data["symbols"].update(symbols or {})
        data["operators"].update(operators or {})
        return Registry(data)


def add(kb: KB, section: str, name: str, spec: dict) -> dict:
    """Persist an addition (symbol / operator / predicate / objective) in the KB's registry after validation."""
    if section not in SECTIONS:
        raise ValueError(f"unknown registry section {section!r}")
    reg = Registry.load(kb)
    errs = (reg.check_new_symbol(name, spec) if section == "symbols" else
            reg.check_new_operator(name, spec) if section == "operators" else [])
    if errs:
        raise ValueError("; ".join(errs))
    p = _path(kb)
    own = json.loads(p.read_text("utf-8")) if p.exists() else {}
    own.setdefault(section, {})[name] = spec
    p.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(p, json.dumps(own, ensure_ascii=False, indent=1))
    return spec


__all__ = ["Registry", "add"]
