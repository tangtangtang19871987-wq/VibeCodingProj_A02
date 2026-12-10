"""Knowledge computation: strict schema, dimensional analysis, symbolic computation with provenance, and the
seven safety properties of rule reasoning. Offline (no model calls)."""
import shutil
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

from test_lkb import fresh_kb  # noqa: E402

from lithokb import sources as S  # noqa: E402
from lithokb.kc import expr as X  # noqa: E402
from lithokb.kc import lang  # noqa: E402
from lithokb.kc import objects as O  # noqa: E402
from lithokb.kc import rules as RU  # noqa: E402
from lithokb.kc.engine import Engine, KCError  # noqa: E402
from lithokb.kc.registry import Registry  # noqa: E402

DOC = """# Optics basics

## Resolution

The resolution is given by R = k1 · λ / NA, where k1 is the process factor.

## Depth of focus

DOF = k2 · λ / NA²

Raising NA reduces the depth of focus.

## Wavelengths

EUV uses a wavelength of 13.5 nm. ArF uses 193 nm.

## Rules

The minimum spacing must be at least 40 nm. A later note says the spacing must not exceed 30 nm.
"""


def ev(quote, lines):
    return [{"path": "opt/basics.md", "lines": lines, "quote": quote}]


class KCBase(unittest.TestCase):
    def setUp(self):
        self.kb = fresh_kb()
        S.put(self.kb, "rev", [{"path": "opt/basics.md", "text": DOC}])
        self.reg = Registry.load(self.kb)

    def tearDown(self):
        shutil.rmtree(self.kb.root)

    def admit(self, raw, approve=True):
        r = O.admit(self.kb, raw, "rev")  # the registry is reloaded: approvals may have extended it
        self.assertTrue(r["ok"], r["errors"])
        if approve:
            O.decide(self.kb, r["object"]["id"], "admin", "approve")
        return r["object"]

    def base(self):
        self.admit({"kind": "law", "expr": "R = k1 * lambda / NA", "evidence": ev("R = k1 · λ / NA", "5")})
        self.admit({"kind": "law", "expr": "DOF = k2 * lambda / NA^2", "evidence": ev("DOF = k2 · λ / NA²", "9")})
        self.admit({"kind": "value", "symbol": "lambda", "value": 13.5, "unit": "nm", "scope": {"technology": "EUV"},
                    "evidence": ev("EUV uses a wavelength of 13.5 nm.", "15")})
        self.admit({"kind": "value", "symbol": "lambda", "value": 193, "unit": "nm", "scope": {"technology": "ArF"},
                    "evidence": ev("ArF uses 193 nm.", "15")})


class TestGrammarAndSchema(KCBase):
    def test_grammar_is_strict_and_canonical(self):
        self.assertEqual(X.text(X.parse("R = k₁ · λ / NA")), "R = k1 * lambda / NA")
        self.assertEqual(X.text(X.parse("DOF = k2*lambda/(NA)²")), "DOF = k2 * lambda / NA^2")
        for bad in ("2 x", "R = import os", "R == ", "a = b; c"):
            with self.assertRaises(X.ExprError):
                X.parse(bad)

    def test_dimension_mismatch_and_unknown_names_are_rejected(self):
        v = O.validate({"kind": "law", "expr": "DOF = k2 * lambda^2 / NA", "evidence": ev("DOF", "9")}, self.reg, self.kb)
        self.assertFalse(v["ok"])
        self.assertIn("different dimensions", v["errors"][0])
        v = O.validate({"kind": "law", "expr": "R = k1 * wavelen / NA", "evidence": ev("R", "5")}, self.reg, self.kb)
        self.assertIn("unknown symbol 'wavelen'", v["errors"][0])
        v = O.validate({"kind": "law", "expr": "I = Imaging(m)", "evidence": ev("R", "5")}, self.reg, self.kb)
        self.assertIn("unknown operator", v["errors"][0])
        v = O.validate({"kind": "law", "expr": "I = Image(lambda)", "evidence": ev("R", "5")}, self.reg, self.kb)
        self.assertIn("expected 1", v["errors"][0])  # Image takes a dimensionless mask field, not a length

    def test_wrong_argument_types_are_rejected(self):  # safety property 4
        v = O.validate({"kind": "effect", "predicate": "decreases", "args": ["NA", "process stability"],
                        "evidence": ev("Raising NA reduces the depth of focus.", "11")}, self.reg, self.kb)
        self.assertFalse(v["ok"])
        self.assertIn("must be a registry quantity", v["errors"][0])
        v = O.validate({"kind": "value", "symbol": "NA", "value": 13.5, "unit": "nm",
                        "evidence": ev("13.5 nm", "15")}, self.reg, self.kb)
        self.assertIn("dimension", v["errors"][0])
        v = O.validate({"kind": "effect", "predicate": "trade_off", "args": ["R", "DOF", "NA"],
                        "evidence": ev("x", "1")}, self.reg, self.kb)
        self.assertIn("computed by the engine", v["errors"][0])

    def test_missing_or_false_evidence_is_rejected(self):  # safety property 5
        v = O.validate({"kind": "effect", "predicate": "decreases", "args": ["NA", "DOF"]}, self.reg, self.kb)
        self.assertIn("no evidence", v["errors"][0])
        v = O.validate({"kind": "effect", "predicate": "decreases", "args": ["NA", "DOF"],
                        "evidence": ev("Raising NA greatly improves the depth of focus.", "11")}, self.reg, self.kb)
        self.assertIn("not found in the source", v["errors"][0])

    def test_vocabulary_grows_only_without_collisions(self):
        v = O.validate({"kind": "law", "expr": "R = k1 * wl / NA", "new_symbols": {"wl": {"kind": "wavelength",
                        "aliases": ["wavelength"]}}, "evidence": ev("R = k1 · λ / NA", "5")}, self.reg, self.kb)
        self.assertIn("already names 'lambda'", v["errors"][0])
        o = self.admit({"kind": "constraint", "expr": "spacing >= 40", "unit": "nm",
                        "new_symbols": {"spacing": {"kind": "length", "aliases": ["minimum spacing"]}},
                        "evidence": ev("The minimum spacing must be at least 40 nm.", "19")})
        self.assertIn("spacing", Registry.load(self.kb).symbols)  # approval added it to the registry
        self.assertEqual(o["symbol"], "spacing")

    def test_redeclaring_a_symbol_with_another_meaning_is_rejected(self):
        # observed: theta (lens acceptance angle) re-used for a diffraction angle → spurious chained conclusions
        v = O.validate({"kind": "law", "expr": "theta = asin(lambda / a)", "new_symbols": {
            "a": {"kind": "length", "label": "opening size"}, "theta": {"kind": "angle", "label": "diffraction angle"}},
            "evidence": ev("R = k1", "5")}, self.reg, self.kb)
        self.assertFalse(v["ok"])
        self.assertIn("already means", v["errors"][0])
        v = O.validate({"kind": "law", "expr": "R = k1 * lambda / NA", "new_symbols": {
            "lambda": {"kind": "wavelength", "label": "the exposure wavelength"}},
            "evidence": ev("R = k1 · λ / NA", "5")}, self.reg, self.kb)
        self.assertTrue(v["ok"], v["errors"])  # same meaning: harmless

    def test_scope_keys_are_canonical(self):
        v = O.validate({"kind": "value", "symbol": "lambda", "value": 13.5, "unit": "nm", "scope": {"Source": "EUV"},
                        "evidence": ev("EUV uses a wavelength of 13.5 nm.", "15")}, self.reg, self.kb)
        self.assertEqual(v["object"]["scope"], {"technology": "EUV"})  # else it would look compatible with ArF

    def test_same_content_merges_evidence(self):
        a = self.admit({"kind": "law", "expr": "R = k1*lambda/NA", "evidence": ev("R = k1 · λ / NA", "5")}, approve=False)
        b = O.admit(self.kb, {"kind": "law", "expr": "R = k1 * lambda / (NA)", "evidence":
                              ev("The resolution is given by R = k1 · λ / NA", "5")}, "rev", reg=self.reg)
        self.assertTrue(b["merged"])
        self.assertEqual(b["object"]["id"], a["id"])


class TestEngine(KCBase):
    def test_evaluate_chains_values_by_scope_and_units(self):
        self.base()
        e = Engine(self.kb)
        r = e.evaluate("R", {"NA": 0.33, "k1": 0.4}, {"technology": "EUV"})
        self.assertAlmostEqual(r["value"], 16.3636, places=3)
        self.assertEqual(r["unit"], "nm")
        self.assertTrue(any(s["step"] == "value" and s["scope"] == {"technology": "EUV"} for s in r["steps"]))
        r2 = e.evaluate("\u5206\u8fa8\u7387", {"NA": 1.35, "k1": 0.28}, {"technology": "ArF"})  # Chinese alias
        self.assertAlmostEqual(r2["value"], 0.28 * 193 / 1.35, places=2)
        with self.assertRaises(KCError):  # scope isolation: no wavelength known for KrF  (safety property 6)
            e.evaluate("R", {"NA": 0.8, "k1": 0.4}, {"technology": "KrF"})
        with self.assertRaises(KCError):
            e.evaluate("R", {"NA": 0.33, "k1": 0.4, "lambda": "13.5 s"})  # wrong unit dimension

    def test_sensitivity_solve_and_law_derived_effects(self):
        self.base()
        e = Engine(self.kb)
        s = e.sensitivity("DOF", "NA")
        self.assertEqual((s["sign"], s["elasticity"]), ("-", -2.0))
        self.assertIn("NA = k1*lambda/R", [x["solution"] for x in e.solve("NA")])
        computed = {f.id for f in e.law_effects()}
        self.assertTrue({"decreases(NA, R)", "decreases(NA, DOF)", "increases(lambda, R)"} <= computed)

    def test_tradeoffs_are_derived_with_proofs(self):  # safety property 1
        self.base()
        e = Engine(self.kb)
        r = e.reason()
        ids = {t["id"] for t in r["tradeoffs"]}
        self.assertIn("trade_off(R, DOF, NA)", ids)  # raising NA improves resolution but costs depth of focus
        proof = e.explain("trade_off(R, DOF, NA)")
        self.assertEqual(proof["by"], "trade-off")
        self.assertTrue(all("premises" in p for p in proof["premises"]))

    def test_contradiction_with_mathematics_is_detected_and_blocks(self):  # safety property 7
        self.base()
        self.admit({"kind": "effect", "predicate": "increases", "args": ["NA", "DOF"],
                    "evidence": ev("Raising NA reduces the depth of focus.", "11")})  # misread by an extractor
        e = Engine(self.kb)
        c = e.consistency()
        self.assertEqual(c["contradict"][0]["atom"], "increases(NA, DOF)")
        r = e.reason()
        self.assertNotIn("trade_off(R, DOF, NA)", {t["id"] for t in r["tradeoffs"]})
        self.assertTrue(any("contested" in b["reason"] for b in r["blocked"]))

    def test_chain_rule_through_operators(self):
        self.admit({"kind": "law", "expr": "I = Image(m)", "evidence": ev("R = k1", "5")})
        self.admit({"kind": "law", "expr": "Z = Resist(I)", "new_symbols": {"Z": {"kind": "field", "aliases": ["resist image"]}},
                    "evidence": ev("R = k1", "5")})
        self.admit({"kind": "law", "expr": "F = sum(w * (Z - Zt)^2)", "new_symbols": {"Zt": {"kind": "field",
                    "aliases": ["target pattern"]}}, "evidence": ev("R = k1", "5")})
        c = Engine(self.kb).chain("F", "m")
        self.assertEqual(c["path"], ["m", "I", "Z", "F"])
        self.assertEqual(c["chain"], "dF/dm = dF/dZ * dZ/dI * dI/dm")
        self.assertIn("Derivative(Image(m), m)", c["factors"][-1]["value"])

    def test_constraints_three_valued_and_conflicts(self):
        self.admit({"kind": "constraint", "expr": "spacing >= 40", "unit": "nm",
                    "new_symbols": {"spacing": {"kind": "length"}},
                    "evidence": ev("The minimum spacing must be at least 40 nm.", "19")})
        self.admit({"kind": "constraint", "expr": "spacing <= 30", "unit": "nm",
                    "evidence": ev("the spacing must not exceed 30 nm", "19")})
        e = Engine(self.kb)
        res = {r["expr"]: r["status"] for r in e.check({"spacing": "35 nm"})}
        self.assertEqual(res, {"spacing >= 40": "violated", "spacing <= 30": "violated"})
        self.assertEqual({r["status"] for r in e.check({})}, {"unknown"})  # no value: unknown, not "satisfied"
        self.assertEqual(len(e.constraint_conflicts()), 1)

    def test_query_language(self):
        self.base()
        e = Engine(self.kb)
        r = lang.run(e, "Evaluate[R, {NA -> 0.55, k1 -> 0.3, lambda -> 13.5 nm}]")
        self.assertAlmostEqual(r["value"], 7.3636, places=3)
        self.assertEqual(lang.run(e, "D[DOF, NA]")["sign"], "-")
        self.assertTrue(lang.run(e, "TradeOffs[NA]")["tradeoffs"])
        with self.assertRaises(KCError):
            lang.run(e, "Launch[rockets]")

    def test_proposed_objects_do_not_compute_until_approved(self):
        self.admit({"kind": "law", "expr": "R = k1 * lambda / NA", "evidence": ev("R = k1 · λ / NA", "5")}, approve=False)
        self.assertEqual(Engine(self.kb).laws, [])
        self.assertEqual(len(Engine(self.kb, include_proposed=True).laws), 1)


class TestReadThenWriteAgreement(KCBase):
    def v(self, raw):
        r = O.validate({**raw, "source": "extracted"}, self.reg, self.kb)
        self.assertTrue(r["ok"], r["errors"])
        return r["object"]

    def test_agreement_conflicts_and_unconfirmed(self):
        from lithokb.kc.formalize import Formalizer
        law = lambda e: self.v({"kind": "law", "expr": e, "evidence": ev("R = k1 · λ / NA", "5")})  # noqa: E731
        eff = lambda p: self.v({"kind": "effect", "predicate": p, "args": ["lambda", "R"],  # noqa: E731
                                "evidence": ev("The resolution is given by", "5")})
        val = self.v({"kind": "value", "symbol": "lambda", "value": 13.5, "unit": "nm", "scope": {"technology": "EUV"},
                      "evidence": ev("EUV uses a wavelength of 13.5 nm.", "15")})
        samples = [[law("R = k1 * lambda / NA"), eff("decreases"), val],
                   [law("R = k1 * lambda / NA"), eff("increases")],
                   [law("R = lambda * k1 / NA"), eff("increases")]]  # reordered: the same law
        acc, amb, unc = Formalizer._agree(samples, 3)
        self.assertEqual([(o["kind"], o["agreement"]) for o in acc], [("law", "3/3")])
        self.assertEqual(sorted((o["predicate"], o["agreement"]) for o in amb), [("decreases", "1/3"), ("increases", "2/3")])
        self.assertTrue(all(o["ambiguous"] and len(o["variants"]) == 2 for o in amb))
        self.assertEqual([(o["kind"], o["agreement"], o["confirmed"]) for o in unc], [("value", "1/3", False)])  # kept

    def test_formalize_runs_read_then_write_k_times(self):
        from lithokb.cards import Cards
        from lithokb.compiler import Compiler
        from lithokb.kc.formalize import Formalizer
        cards = Cards(self.kb)
        f = Formalizer(self.kb, Compiler(self.kb, cards))
        r = f.run("admin", {**self.kb.config["llm"], "backend": "mock"}, ["opt/basics.md"])
        self.assertEqual((r["samples"], r["two_pass"]), (3, True))
        self.assertGreaterEqual(r["accepted"], 2)  # R = ..., DOF = ... (mock proposes the equations it sees)
        laws = [o for o in O.load_all(self.kb, "proposed") if o["kind"] == "law"]
        self.assertTrue(laws and all(o["agreement"] == "3/3" for o in laws))
        run = Compiler(self.kb, cards).trace(f.kb.root and __import__("json").loads(
            next((self.kb.root / "compiled" / "kc").glob("*.json")).read_text())["run"])["run"]
        nodes = [g["node"] for g in run["graph"] if g["graph"] == "formalize"]
        self.assertEqual(nodes.count("read"), 3)
        self.assertIn("agree", nodes)


class TestIRGraph(KCBase):
    def test_why_impact_and_truth_maintenance(self):
        from lithokb.kc import ir
        self.base()
        g = ir.build(self.kb)
        t = "fact:trade_off(R, DOF, NA)"
        self.assertIn(t, g.nodes)
        why = g.why(t)
        flat = __import__("json").dumps(why)
        self.assertIn("src:opt/basics.md#L5", flat)   # down to the cited lines of both laws
        self.assertIn("src:opt/basics.md#L9", flat)
        self.assertIn("flowchart TD", g.mermaid(t))
        law_r = next(o["id"] for o in O.load_all(self.kb) if o.get("defines") == "R")
        imp = g.impact(f"obj:{law_r}")
        self.assertIn(t, imp["fact"])                       # the trade-off rests on the Rayleigh law
        self.assertNotIn("fact:decreases(NA, DOF)", imp["fact"])  # the DOF law's facts do not
        # rejecting the law removes exactly what rested on it
        O.decide(self.kb, law_r, "admin", "reject", "test")
        g2 = ir.build(self.kb)
        self.assertNotIn(t, g2.nodes)
        self.assertIn("fact:decreases(NA, DOF)", g2.nodes)
        # a source change makes the objects verified against the old version stale, with their facts
        self.assertEqual(ir.stale(self.kb)["stale_objects"], [])
        S.put(self.kb, "rev", [{"path": "opt/basics.md", "text": DOC.replace("ArF uses 193 nm.", "ArF uses 193.4 nm.")}])
        st = ir.stale(self.kb)
        self.assertEqual(st["changed_sources"], ["opt/basics.md"])
        self.assertTrue(st["stale_objects"] and "fact:decreases(NA, DOF)" in st["stale_facts"])


class TestDomainPacks(KCBase):
    def test_core_only_registry_and_pack_induction_with_mock(self):
        import json as _j
        from lithokb.cards import Cards
        from lithokb.compiler import Compiler
        from lithokb.kc.induce import Inducer, approve
        core = Registry.load(self.kb, pack="core")
        self.assertEqual(core.symbols, {})                   # the core knows no domain quantities
        self.assertIn("length", core.data["kinds"])
        self.assertIn("NA", Registry.load(self.kb).symbols)  # the lithography pack is the default
        cards = Cards(self.kb)
        r = Inducer(self.kb, Compiler(self.kb, cards)).run("admin", {**self.kb.config["llm"], "backend": "mock"}, "optics")
        self.assertEqual(r["status"], "done", r)
        self.assertGreaterEqual(r["symbols_accepted"], 2)   # R and DOF from the equations
        res = approve(self.kb, r["proposal"], "admin")
        self.assertEqual(res["pack"], "optics")
        reg = Registry.load(self.kb)
        self.assertEqual(reg.data.get("pack"), "optics")
        self.assertIn("DOF", reg.symbols)
        self.assertNotIn("NA", reg.symbols)                  # only what was induced
        prop = _j.loads((self.kb.root / "compute" / "packs" / r["proposal"]).read_text())
        self.assertEqual(prop["status"], "approved")

    def test_merge_unites_aliases_and_rejects_collisions(self):
        from lithokb.cards import verify_evidence
        from lithokb.kc.induce import merge_and_validate
        core = Registry.load(self.kb, pack="core")
        parts = [{"symbols": {"lambda": {"kind": "wavelength", "label": "wavelength", "aliases": ["wavelength"]}}},
                 {"symbols": {"wl": {"kind": "wavelength", "label": "exposure wavelength", "aliases": ["wavelength", "lam"]},
                              "R": {"kind": "length", "label": "resolution", "aliases": ["resolution"]}},
                  "objectives": {"resolution": "minimize"}}]
        pack, rep = merge_and_validate(self.kb, core, parts, verify_evidence)
        self.assertEqual(sorted(pack["symbols"]), ["R", "lambda"])           # wl was the same quantity
        self.assertIn("lam", pack["symbols"]["lambda"]["aliases"])
        self.assertEqual(pack["objectives"], {"R": "minimize"})


class TestTypeInferenceAndBridges(KCBase):
    def test_inferred_dimension_exposes_a_conflation(self):
        from lithokb.kc import typeinfer as TI
        from lithokb.kc.registry import add
        # a pack where the resolution symbol has no dimension, as an induced pack once had
        add(self.kb, "symbols", "Res", {"kind": "generic", "label": "resolution", "aliases": ["resolution limit"]})
        add(self.kb, "symbols", "Cost", {"kind": "cost", "label": "cost"})
        self.admit({"kind": "law", "expr": "Res = k1 * lambda / NA", "evidence": ev("R = k1 · λ / NA", "5")})
        self.admit({"kind": "law", "expr": "Cost = sum(w * EPE^2) + Res", "evidence": ev("R = k1", "5")})  # passes: Res untyped
        r = TI.apply(self.kb)
        self.assertEqual(r["assigned"]["Res"]["dim"], "L")
        self.assertEqual(len(r["now_invalid"]), 1)
        self.assertIn("different dimensions", r["now_invalid"][0]["errors"][0])

    def test_bridge_symbol_between_unrelated_law_groups(self):
        from lithokb.kc import ir
        mk = lambda e, p: {"kind": "law", "id": e, "canonical": e, "defines": e.split(" = ")[0],  # noqa: E731
                           "inputs": [x for x in __import__("re").findall(r"[A-Za-z_]\w*", e.split(" = ")[1])],
                           "evidence": [{"path": p}]}
        objs = [mk("I_D = mu * w / ell", "mosfet.md"), mk("tau = R_w * C_w * ell", "wires.md"),
                mk("R = k1 * lam / NA", "optics.md"), mk("DOF = k2 * lam / NA", "optics.md")]
        b = {x["symbol"] for x in ir.bridges(objs)}
        self.assertEqual(b, {"ell"})   # lam and NA are shared within one topic: not bridges


class TestNaturalLanguageQueries(KCBase):
    def test_compiled_queries_computed_or_abstained(self):
        from lithokb.cards import Cards
        from lithokb.compiler import Compiler
        from lithokb.kc import nlq
        self.base()
        comp = Compiler(self.kb, Cards(self.kb))
        cfg = {**self.kb.config["llm"], "backend": "mock"}
        r = nlq.answer(self.kb, comp, {"id": "t1", "timeline": []}, cfg, "What is R for NA = 0.33, k1 = 0.4, lambda = 13.5 nm?")
        self.assertEqual(r["status"], "computed", r)
        self.assertIn("R = 16.3636 nm", r["answer_md"])
        r2 = nlq.answer(self.kb, comp, {"id": "t2", "timeline": []}, cfg, "Who invented the stepper?")
        self.assertEqual(r2["status"], "abstained")
        self.assertEqual(nlq.parse_reply("think\nQUERIES:\nEvaluate[R, {NA -> 1}]\nnot a query"), (["Evaluate[R, {NA -> 1}]"], ""))

    def test_cross_check(self):
        from lithokb.kc.nlq import cross_check
        res = {"status": "computed", "answer_md": "R = 16.3636 nm",
               "results": [{"result": {"head": "Evaluate", "value": 16.3636, "si": 1.63636e-8}}]}
        self.assertEqual(cross_check("R is about 16.36 nm.", res)["status"], "verified")
        self.assertEqual(cross_check("R is about 12 nm.", res)["status"], "disagrees")
        inf = {"status": "computed", "results": [{"result": {"head": "Evaluate", "infeasible": "NA = 2.9 is outside", "value": 2.9}}]}
        self.assertEqual(cross_check("NA = 2.9 would be needed.", inf)["status"], "disagrees")
        self.assertEqual(cross_check("This is impossible: NA would exceed 1.8.", inf)["status"], "verified")
        self.assertEqual(cross_check("x", {"status": "abstained"})["status"], "not_computed")

    def test_ratio_cancels_unknowns_and_infeasible_results_are_flagged(self):
        self.base()
        e = Engine(self.kb)
        self.assertAlmostEqual(lang.run(e, "Ratio[DOF, {NA -> 0.55}, {NA -> 0.33}]")["ratio"], 0.36, places=4)
        r = lang.run(e, "Evaluate[NA, {R -> 20 nm, k1 -> 0.3}, {technology -> ArF}]")
        self.assertIn("outside its physical range", r["infeasible"])
        # per-side scopes: R(EUV) / R(ArF) with the same k1 and NA is the wavelength ratio
        self.assertAlmostEqual(lang.run(e, "Ratio[R, {technology -> EUV}, {technology -> ArF}]")["ratio"], 13.5 / 193, places=6)
        with self.assertRaises(KCError):  # identical sides are an error, not "1.0"
            lang.run(e, "Ratio[DOF, {}, {}]")
        # a target linked by a law to what is given is solved, not looked up
        self.assertAlmostEqual(lang.run(e, "Evaluate[lambda, {R -> 10 nm, k1 -> 0.3, NA -> 0.405}, {technology -> EUV}]")["value"],
                               13.5, places=3)


class TestInjectionBenchmark(KCBase):
    def test_checkers_catch_designed_errors_and_report_blind_spots(self):
        from lithokb.kc import inject
        self.base()
        self.admit({"kind": "effect", "predicate": "decreases", "args": ["NA", "DOF"],
                    "evidence": ev("Raising NA reduces the depth of focus.", "11")})
        r = inject.run(self.kb)
        by = r["by_kind"]
        self.assertEqual(by["effect sign flipped"]["rate"], 1.0)                  # contradicts DOF = k2*lambda/NA^2
        self.assertEqual(by["value: conflicting duplicate in the same scope"]["rate"], 1.0)
        self.assertEqual(by["fabricated quote"]["rate"], 1.0)
        self.assertEqual(by["law: wrong numeric coefficient (no checker designed for it)"]["detected"], 0)  # a blind spot
        self.assertEqual(r["false_alarms_on_clean_set"], {})


class TestAskIntegration(KCBase):
    def test_question_with_numbers_is_computed_and_reaches_the_answer_prompt(self):
        from test_lkb import user
        from lithokb.ask import Asker
        from lithokb.cards import Cards
        from lithokb.compiler import Compiler
        from lithokb.kc.context import for_question
        self.base()
        q = "For EUV, what is the resolution R at NA = 0.33 and k1 = 0.4? How does DOF change?"
        kc = for_question(self.kb, q)
        ev_ = [i for i in kc["items"] if i["kind"] == "evaluation"]
        self.assertTrue(ev_ and "16.3636 nm" in ev_[0]["text"], kc["items"])
        self.assertTrue(any(i["kind"] == "trade-off" for i in kc["items"]))
        cards = Cards(self.kb)
        r = Asker(self.kb, cards, Compiler(self.kb, cards)).ask(user(self.kb, "rev"), q,
                                                                {**self.kb.config["llm"], "backend": "mock"}, include_unpublished=True)
        self.assertEqual(r["status"], "done", r.get("error"))
        self.assertIn("compute", [g["node"] for g in r["graph"] if g["graph"] == "ask"])
        self.assertTrue(r["computed"]["items"])
        r2 = Asker(self.kb, cards, Compiler(self.kb, cards)).ask(user(self.kb, "rev"), q, {**self.kb.config["llm"], "backend": "mock"},
                                                                 include_unpublished=True, features={"compute": False})
        self.assertNotIn("computed", r2)


class TestRuleSafety(unittest.TestCase):
    """Rules over facts: the seven safety properties (1, 4, 5, 6, 7 are also covered above with real objects)."""

    def setUp(self):
        self.reg = Registry.load(None)
        self.rule = {"name": "refresh", "vars": {"P": "any", "G": "any"},
                     "when": [["requires", "P", "reinit"], ["depends_on", "G", "P"], ["not", "effective_only_in", "P", "init"]],
                     "then": ["precedes", "reinit", "G"]}

    def fb(self, *facts):
        fb = RU.FactBase(self.reg)
        for f in facts:
            fb.add(f)
        return fb

    def test_rule_is_checked_statically(self):
        self.assertEqual(RU.check_rule(self.rule, self.reg), [])
        bad = {"vars": {"P": "any"}, "when": [["not", "requires", "P", "Q"]], "then": ["precedes", "P", "Q"]}
        self.assertTrue(any("unsafe" in e for e in RU.check_rule({**bad, "vars": {"P": "any", "Q": "any"}}, self.reg)))
        self.assertTrue(RU.check_rule({"vars": {"P": "any"}, "when": [["nonsense", "P"]], "then": ["requires", "P", "P"]}, self.reg))

    def test_all_true_derives(self):
        fb = self.fb(RU.Fact("requires", ("weight", "reinit"), True, {}, ["e1"]),
                     RU.Fact("depends_on", ("gradient", "weight"), True, {}, ["e2"]),
                     RU.Fact("effective_only_in", ("weight", "init"), False, {}, ["e3"]))
        r = RU.run(fb, [self.rule])
        self.assertEqual([d["id"] for d in r["derived"]], ["precedes(reinit, gradient)"])
        self.assertEqual(r["derived"][0]["support"], ["e1", "e2", "e3"])

    def test_unknown_condition_does_not_fire_but_is_reported(self):  # safety property 2
        fb = self.fb(RU.Fact("requires", ("weight", "reinit"), True), RU.Fact("depends_on", ("gradient", "weight"), True))
        r = RU.run(fb, [self.rule])
        self.assertEqual(r["derived"], [])
        self.assertEqual(r["pending"][0]["missing"], ["not effective_only_in(weight, init)"])

    def test_false_condition_blocks(self):  # safety property 3
        fb = self.fb(RU.Fact("requires", ("weight", "reinit"), True), RU.Fact("depends_on", ("gradient", "weight"), True),
                     RU.Fact("effective_only_in", ("weight", "init"), True))
        r = RU.run(fb, [self.rule])
        self.assertEqual(r["derived"], [])
        self.assertIn("is false", r["blocked"][0]["reason"])

    def test_scopes_are_not_mixed(self):  # safety property 6
        fb = self.fb(RU.Fact("requires", ("weight", "reinit"), True, {"tool": "v1"}),
                     RU.Fact("depends_on", ("gradient", "weight"), True, {"tool": "v2"}),
                     RU.Fact("effective_only_in", ("weight", "init"), False))
        self.assertEqual(RU.run(fb, [self.rule])["derived"], [])

    def test_rebuttal_blocks(self):  # safety property 7
        fb = self.fb(RU.Fact("requires", ("weight", "reinit"), True, {}, ["e1"]),
                     RU.Fact("requires", ("weight", "reinit"), False, {}, ["e9"]),  # another source denies it
                     RU.Fact("depends_on", ("gradient", "weight"), True),
                     RU.Fact("effective_only_in", ("weight", "init"), False))
        r = RU.run(fb, [self.rule])
        self.assertEqual(r["derived"], [])
        self.assertTrue(r["conflicts"])
        self.assertIn("contested", r["blocked"][0]["reason"])


if __name__ == "__main__":
    unittest.main()
