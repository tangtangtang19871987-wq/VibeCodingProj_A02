# Knowledge computation in LithoKB

Knowledge that only a language model can read is a description. Knowledge that a program can evaluate,
differentiate, combine and check is a model of the domain. This document describes the layer that turns LithoKB's
knowledge from the first kind into the second, why it is built the way it is, and what it showed on the ASML
computational-lithography corpus.

## 1. What "computable" means here

Retrieval systems (vectors, BM25, graphs, PageIndex) all end the same way: text is handed to a model, which reads
it and writes an answer. Whatever the model gets wrong while reading (a sign, a direction, a symbol that means two
things) cannot be detected, because the knowledge never existed outside the model's reading of it.

The computation layer takes a different route, in the spirit of Wolfram's design:

1. **Everything is an expression.** A law is `R = k1 * lambda / NA`, a constraint is `spacing >= 40` (in nm), a
   dataflow step is `I = Image(m)`, a relation is `decreases(NA, DOF)`, a rule is a Horn clause over relations,
   and a query is itself an expression: `Evaluate[R, {NA -> 0.55, k1 -> 0.3}, {technology -> EUV}]`.
2. **Symbols are typed entities, not words.** `lambda` is a quantity of kind *wavelength* (dimension L, positive),
   with aliases (λ, wavelength, the Chinese terms); `NA` is a *numerical aperture* (dimensionless, 0–1.8). The same
   letter in different meanings needs different symbols: the regularisation weight written λ in a cost function
   is `reg_weight`, not the wavelength.
3. **Computation is symbolic first.** SymPy (imported lazily) solves, differentiates, simplifies and decides signs
   under the kinds' assumptions; numbers come last, with unit conversion and dimension checks.
4. **Every result has a derivation.** A value lists its steps, laws and values (with their scope). A derived
   relation has a proof tree that ends in source objects, and every source object has a verified verbatim quote.

The layer sits next to the cards, wiki, PageIndex and graph. It does not replace reading; it adds what reading
cannot give: values computed from formulas, consequences of formulas no sentence states, and checks of what the
model claims to have read.

## 2. From language-model semantics back to a strict schema

The model is used only to *propose*; a deterministic gate decides.

```
source sections with formulas, values, constraints (detected deterministically)
   → LLM proposes objects in the registry vocabulary  (FORMALIZE graph: generate → check → validate → correct → validate)
   → validate(): grammar · known symbols/operators/predicates/units · dimensions · argument types
                 · vocabulary-growth rules · verbatim quote in the cited lines
   → store as "proposed"   → engine-assisted human review   → "approved" → takes part in computation
```

**The grammar is deliberately small.** Names, numbers, `+ - * / ^`, parentheses, a whitelist of functions,
`sum(...)` for sums over evaluation points, declared operators and one relation. No implicit products and no
`eval`: anything outside the grammar gets an exact error message that the model can correct.

**Read first, then write; several independent readings** (after "The Format Tax" and VeriMed, both 2026). The
model first writes plain-language notes on every formula, value, constraint and effect: directions are rewritten
step by step into "when X increases, Y …", letters are mapped to their meaning here, requirements are told apart
from typical values, thresholds and ranges. No JSON is requested in this pass. A second call turns text plus notes
into objects. The read → write pipeline runs K times independently (`kc.samples`, default 3). Each object
records its agreement ("3/3", "2/3", "1/3"); conflicts on the same target (opposite directions for one pair of
quantities, different values for one symbol and scope) are flagged `ambiguous` with all variants for review.
Objects only one reading proposed are kept as *unconfirmed*: the readings differ mostly in what they pick, so
silence is not disagreement.

**The registry grows under control** (`kc/registry.py`, `registry_core.json`, `packs/`). A new symbol must have an
existing kind. Its name and every alias must not already name another symbol, which is the "is there already an
equivalent?" check. An object may not re-declare an existing name with a different meaning. Scope keys are
canonical (`source: EUV` becomes `technology: EUV`). Approving an object that brings vocabulary adds the
vocabulary to the registry.

**Object kinds** (`kc/objects.py`):

| Kind | Example |
|---|---|
| law | `R = k1 * lambda / NA`. The left side is the symbol defined; inputs and operators are recorded. |
| value | `lambda = 13.5 nm` in scope `{technology: EUV}`. Converted to SI, checked against the kind's range. |
| effect | `decreases(NA, DOF)`, arguments in the order cause, effect; `negated: true` records a source that denies it. |
| constraint | a bound (`EPE <= 5 nm` in scope `{node: 7nm}`) or a general condition (`max(EPE) < tol`). |
| rule | `when: [atoms] → then: atom`, with typed variables. |

## 3. The engine (`kc/engine.py`, `kc/rules.py`, `kc/lang.py`)

| Operation | What it computes |
|---|---|
| `Evaluate[R, {NA -> 0.33, k1 -> 0.4}, {technology -> EUV}]` | Finds the law for `R`, takes the inputs from the bindings or from approved values in a compatible scope (λ = 13.5 nm for EUV), chains laws (NA from `n`, `theta`), converts units, and shows every step with its source. |
| `Solve[NA]` | Every approved law rearranged for `NA`. |
| `D[DOF, NA]` | Composes laws until `DOF` is expressed through `NA`, then gives ∂DOF/∂NA = −2·k2·λ/NA³, the sign (symbolic from the kinds' assumptions; otherwise sampled over declared ranges and labelled as such), and the elasticity −2 ("+1 % NA → −2 % DOF"). |
| `Chain[F, m]` | The chain rule along every dataflow path from `m` to `F`. Operators stay symbolic (`Derivative(Image(m), m)`), so the structure of a gradient (∂F/∂m = ∂F/∂Z · ∂Z/∂I · ∂I/∂m) is computed, not described. |
| law-derived effects | For every pair of quantities connected by laws, the sign of the partial derivative becomes a fact with a proof (`decreases(NA, R)` because ∂R/∂NA = −k1·λ/NA²). No sentence needs to state it. |
| `Consistency[]` | Each stated effect is compared with the computed effects: *agree*, *contradict* (opposite sign) or *reversed* (cause and effect swapped; an inverse monotone function keeps the sign). |
| `TradeOffs[]` | Rules over stated and computed facts plus the registry's objectives (minimise R, maximise DOF). Example: raising NA improves R but worsens DOF, with a full proof tree. |
| `Check[{EPE -> 3 nm}, {node -> 7nm}]` | Constraints in scope: *satisfied*, *violated* or *unknown*. A missing value means unknown, never "satisfied". Constraints whose feasible interval is empty are reported. |
| `Pending[]` | Conclusions that would follow if one more fact were known: what to ask, read or measure next. |

**The seven safety properties of reasoning** are each covered by a test in `tests/test_kc.py`:

1. A rule derives a conclusion when all its conditions are true.
2. An unknown condition does not fire the rule (there is no closed-world assumption); the instance is reported as *pending*.
3. A false condition (an explicit denial) blocks the rule.
4. Wrong argument types are rejected when the object is admitted.
5. Knowledge without verifiable evidence is rejected.
6. Knowledge from different scopes is never combined.
7. A rebuttal (the same atom both asserted and denied, or opposite monotone effects) makes the atom *contested*; every rule that needs it is blocked and the conflict is reported.

## 4. Where it reaches the user

- **Ask** (`ask.py`): a `compute` node in the ASK graph sits between read and answer. When the question mentions
  quantities the approved objects use, the engine contributes computed items with their source quotes: laws,
  values, sensitivities, trade-offs, chain rules, gaps, and warnings about statements that contradict the
  formulas. Numbers in the question are bound to quantities ("NA = 0.55", "k1 0.3"), and a scope named in it
  ("EUV") is applied, as a calculator would. Items the answer cites as `[kcN]` bring their source quotes into the
  verified evidence. The "How LithoKB found this" panel lists the computed items.
- **Web UI → Compute**: a query console with examples, the approved objects with evidence, and approve/reject
  buttons for reviewers. It also shows the engine's review: contradictions, swapped causes, conflicting
  constraints, derived trade-offs and blocked conclusions.
- **Agents**: the MCP tool `compute` (the query language) and `computed` in the `retrieve` pack.
- **CLI**: `lkb kc status | formalize | list | show | approve | reject | q '<query>' [--preview] | review | registry`.
- **API**: `GET /api/kc`, `POST /api/kc/query`, `GET /api/kc/review`, `POST /api/kc/<id>/approve|reject`.

## 5. What it showed on the ASML corpus (glm-5.3-flash, about $0.06 for three formalisation passes)

**Formalisation.** 162 candidate sections in 30 documents. Three prompt versions were each run over the whole corpus.

| Pass | Objects accepted by the strict gate | Rejected by the gate | Engine findings in the accepted objects |
|---|---|---|---|
| v1 | 116 | 14 | 2 contradictions (λ, k1 vs R); 3 conflicting-constraint pairs (a hotspot threshold "EPE > 10 nm" taken as a constraint) |
| v2 (direction note on R, "thresholds are not constraints") | 68 (+15 merged) | 12 | 4 contradictions, 2 reversed — the errors moved to swapped arguments |
| v3 (arguments ordered cause, effect) | 79 (+19 merged) | 7 | 2 contradictions, 0 reversed, 0 constraint conflicts |

The decisive observation: one sentence was misread in **all three** passes. "Shortening the wavelength is the
fundamental way to improve resolution" was turned into "λ lowers R"; the correct reading is that λ *raises* R,
because R is the smallest resolvable half-pitch. The prompt changes did not fix it. The engine caught it every
time, because ∂R/∂λ = k1/NA > 0 follows from the approved Rayleigh formula. A model's reading of language cannot
be checked against the model itself; it can be checked against mathematics.

Three more hazards were found only because the knowledge was formal:

- **Symbol conflation.** θ in the single-slit relation sin θ ≈ λ/a (a diffraction angle) was bound to θ in
  NA = n·sin θ (the lens acceptance angle). The engine then chained the two laws and derived a spurious trade-off
  through the slit width. The proof tree made the cause obvious. Fix: re-declaring an existing symbol with
  another meaning is now rejected.
- **Scope keys.** `{source: EUV}` and `{technology: EUV}` are different keys, so each looked compatible with the
  other's opposite. An EUV wavelength could have entered an ArF calculation. Fix: canonical scope keys.
- **Requirements recorded as values.** "EPE = 5 nm" was recorded for what is a specification limit (EPE ≤ 5 nm).
  This one was caught in review, not by the engine.

**Read first, then write; independent readings (ablation, whole corpus, from empty stores, default registry).**
"Law-checkable effects" are stated effects on pairs that the approved Rayleigh / DOF / NA laws decide; the
direction is scored against the derivative.

| Configuration | Objects | Ambiguous | Law-checkable effects | Contradict the formulas | Direction accuracy | Cost |
|---|---|---|---|---|---|---|
| v3: write JSON directly, 1 reading | 79 | 0 | 4 | 2 (λ, k1 vs R) | 0.50 | $0.017 |
| read → write, 1 reading | 168 | 4 | 7 | 1 | 0.86 | $0.042 |
| write directly, 3 readings | 138 | 8 | 7 | 4 | 0.43 | $0.050 |
| **read → write, 3 readings** | **255** | **15** | **9** | **1 (caught by the engine)** | **0.89** | $0.142 |

Findings:

- **The reading pass is what fixes the misreading.** "Shortening the wavelength improves resolution" was misread
  in every earlier pass. It is read correctly with the reading pass (λ and k1 both raise R), and the number of
  objects doubles. A format instruction in the same call as the reading hurts the reading.
- **A vote amplifies consistent errors.** Without the reading pass, three independent readings agreed 3/3 on the
  wrong direction for both λ and k1. Disagreement signals ambiguity, but agreement does not signal correctness.
- **Strict majority voting destroys recall.** The readings differ mainly in what they extract: 97 of 121 distinct
  objects appeared in only one of three readings. Keeping unconfirmed objects with their agreement, and flagging
  only real conflicts, gives the largest store. With three readings, the key sentence was flagged ambiguous
  (2 correct, 1 wrong) instead of entering silently.
- **The remaining misreading was caught by the engine.** "EUV shortened the wavelength, but stochastic effects
  became prominent" was read as "λ lowers R" in one reading of three. Scoring the ablation also exposed an
  engine defect: a scoped duplicate of the Rayleigh law narrowed the derived effects, so this contradiction was
  first missed. The fix is to compose with the least restricted law first.
- **Caveat.** The law-checkable set is small (4–9 effects). These numbers show the mechanism working on the
  sentences that matter here, not an accuracy estimate. The planned error-injection benchmark is the proper
  measurement.

**Review.** An engine-assisted provisional review (by the assistant, recorded in each object's history) approved
60 objects and rejected 19, each with a stated reason. Approved: 7 laws, 12 values, 28 effects and 13 constraints.
After approval: 0 contradictions and 0 conflicting constraints. Derived trade-offs:

- through NA, n and θ: resolution against depth of focus;
- through λ: resolution against depth of focus;
- through λ: depth of focus against EPE (proximity effects). This one combines a stated effect with a formula; no
  sentence says it.

These decisions are the user's to confirm.

**Answer quality (18 golden questions, ×2 repeats; q15–q18 are new computational questions added by the assistant for review).**

| Configuration | Doc recall | Section recall | Key points | Grounding |
|---|---|---|---|---|
| compute off | 0.913 (0.89–0.93) | 0.771 | 0.947 (0.94–0.95) | 0.930 |
| compute on | 0.924 (0.92–0.93) | 0.784 | 0.963 (0.95–0.97) | 0.957 |

The gain in key points is small (+0.016; the ranges barely touch). The numeric questions (q15–q17) were answered
correctly even without the engine, because the model does the arithmetic once the formula is in the reading
material. Answers with computed knowledge are more quantitative, for example "the depth of focus is lost twice as
fast as resolution is gained", which is the elasticity −2 against −1. The value of this layer is therefore not
mainly in the answer score on these questions. It lies in:

- **checking knowledge**: errors a reader-model makes and cannot see;
- **conclusions with proofs**: trade-offs, sensitivities, gaps;
- **a precise interface for agents and engineers**: `Evaluate`, `Solve`, `D`, `Chain`, `Check`.

## 6. Limits and next steps

- **The engine cannot catch what no formula covers.** For example `increases(SMO, R)` (a "better resolution"
  confusion with no law behind it) is caught only by review or by a rule. Directional checks need formulas or
  explicit objectives.
- **Gradient chains need formal dataflow.** The corpus describes the imaging → resist → EPE chain in prose; the
  extractor proposed `I = Image(m)` once (v1) but not in v3, so `Chain[F, m]` reports the gap. It does not invent
  the chain. Adding an operator vocabulary for the imaging pipeline (Image, Resist, Contour, EPE) is the next step.
- **Values carry the source's own errors.** The table "NA 0.33 – 0.55 (immersion)" is faithfully extracted and
  physically wrong; ranges are better recorded as intervals than as values.
- **Software behaviour as a source.** Probes and collectors for an EDA tool's Python API (parameter lifecycle,
  conditional dependencies) fit the same object model: an observation becomes evidence; `requires`, `precedes`
  and `effective_only_in` facts are checked by the same rules. They need a real API to run against.


## 7. The knowledge IR as a system: dependency graph, domain packs, query compiler, benchmark

Four components turn the computation layer into a systematic intermediate representation:

| Component | What it does | Module |
|---|---|---|
| Dependency graph with truth maintenance | Sources, objects, symbols and derived facts are typed nodes; *supports / defines / uses / asserts / derives / contradicts* are edges. `Why[x]` gives the derivation down to source lines (with a Mermaid chart), `Impact[x]` everything resting on a node, `Stale[]` the objects verified against an older source version and every fact on them. Derived facts are never stored, so recomputation after a change is exact. | `kc/ir.py` |
| Domain packs | A domain-independent core (SI-complete kinds and units, predicates with reasoning properties, scope keys) plus a domain pack (symbols, operators, objectives). Packs are **induced** from the corpus (read → write → gate) and approved as a whole. **Dimension inference** types the untyped symbols from laws and values and re-validates; **bridge detection** flags symbols that join unrelated law groups (possible conflations of same-dimension concepts). | `kc/induce.py`, `kc/typeinfer.py`, `ir.bridges` |
| Natural language → IR | The model translates a question into engine queries (reasoning first, then the query block), twice and independently. The engine computes, code writes the answer, and disagreement or failure means abstention. In Ask, this independent computation **cross-checks** the model's answer. | `kc/nlq.py` |
| Error-injection benchmark | Known error kinds are injected into the approved objects; the benchmark reports detection per checker and false alarms on the clean set. | `kc/inject.py`, `lkb kc bench` |

### Results

**Pack induction (lithography corpus, core-only start, $0.02, no human edits).**
- Coverage: all 15 symbols of the hand-written pack were induced, 13 with the same dimension, and all 4 hand-written objectives were reproduced; about 88 further symbols and 42 operators were induced as well.
- Defects: untyped R, wrong aliases ("λ/NA", "standard deviation"), θ merged with the diffraction angle, and design parameters given as objectives.
- Formalisation with the unedited induced pack: 285 objects (168 with the hand pack) and 9/10 law-checkable effects agreeing; the one disagreement came from the untyped R.
- Dimension inference then typed R as a length. Validation rejected `C = sum(w·EPE²) + R` ("L² vs L") and "R = 0.4 x" — the two conflation objects — with no human involved.

**Second domain (two short device documents written for the test, so a portability check, not a quality measurement).**
- The run found two core gaps: there was no current dimension, and formula detection missed decimal coefficients. Both were fixed.
- Induction then gave 22 symbols with correct kinds, all 5 laws formalised with no rejections, I_D computed correctly (1.44 mA), and 4/4 stated effects agreeing with the laws.
- Bridge detection found the conflation of channel length with wire length (and of width), which had produced a spurious trade-off.
- Across the three knowledge bases, bridge detection flagged 4 true conflations (ell, w, R, Delta) and 4 false positives (λ, n, EPE, m). It missed θ because both of its uses came from the same document.

**Computational questions (47 in total: 20 used for development, 15 held out, 12 held out after a second round of fixes; ground truth by independent arithmetic).**

| | Development (20) | Held out 1 (15) | Held out 2 (12) |
|---|---|---|---|
| Plain answering (retrieval + model) | 20/20 | 14/15 | 12/12 |
| NL → IR (final version) | 16 correct, 3 abstained, 1 wrong | 13 correct, 2 wrong | 9 correct, 2 abstained, 1 wrong |

The compiler is **not** more accurate than the model on single-formula arithmetic. Its errors are mistranslations: a ratio written the wrong way round, a missing per-side scope, and an NA limit that differs by technology but is not known to the vocabulary. Two independent translations turn most of these into abstentions.

Its distinctive value is elsewhere. The plain answers' only two errors were infeasible configurations presented as answers (NA = 2.9, NA = 3.2), and the engine flagged both. Hence the design: the engine **cross-checks** the model's answer ("verified by computation" / "the engine computes a different result") rather than replacing it. On these questions, every plain-answer error would have been flagged, at about 3 false alarms in 47.

**Error injection (60 approved lithography objects, 120 injections).**

| Error kind | Detected | Checker |
|---|---|---|
| Contradicting constraint | 11/11 | constraint conflicts |
| Conflicting value in the same scope | 12/12 | value conflicts |
| Wrong unit; out-of-range value; misspelled symbol | 12/12 | gate |
| Effect flipped or swapped where a law covers it | 4/4 | consistency |
| Fabricated quote | 60/60 | gate / evidence notes |
| Same-dimension conflation | 1/1 | bridges |
| Wrong exponent | 3/6 | gate (exponents of dimensionless symbols pass) |
| Wrong numeric coefficient | 0/2 | none (blind spot) |
| Effect flipped where no law covers it | 0/12 | none (blind spot) |

Overall, 103 of the 106 injections of the kinds the checkers are designed for were detected (97 %), and 103 of 120 injections in all (86 %). The clean set raised one false alarm (a bridge on λ). Several kinds have only 2–7 cases, so these numbers show the mechanisms working, not precise rates.

The blind spots point to the next evidence sources:
- numerical consistency of laws with measured values;
- simulation for effects that no formula covers;
- text that encodes exponents ("inversely proportional to the square").
