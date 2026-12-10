# Binding a coding task to the knowledge base, without hand-written mappings (2026-12)

The requirement: the knowledge system must guide a program (an ILT recipe, exposure settings, any tunable code)
by deriving the connection itself. Per-task mappings written by hand do not count, however well they work.

## Audit: what was hand-written before

The earlier ILT experiment (`docs/experiment-ilt-recipe.md`) worked, but its bridge to the knowledge base was
hand-written:

| Hand-written piece | Purpose | Replaced by |
|---|---|---|
| `PARAM_SYMBOL`, `METRIC_SYMBOL` | recipe parameter / metric -> knowledge-base symbol | grounding (two independent model readings, dimension gate) |
| `BINDING_SYMBOLS` | vocabulary for `m_complexity`, `m_mrc`, ... | task-local symbols created from the code's own docs |
| `SAME`, `TEXT_PARAM_SYMS`, `TEXT_METRIC_SYMS` | corpus synonyms for code items | grounding plus signed path search |
| one-step chain logic plus an ad hoc `conflicts_with` rule | composing corpus effects | path search over the engine's fact base, signs from the core vocabulary |
| score weights copied into the knowledge table | dScore/dmetric | finite differences of the program's own objective |
| `LOG` parameter set | search-space scaling | rule: log scale when high/low >= 20 |

The core (`lithokb/kc/`) had no domain logic. All of the hand work sat in this bridge, and it was removed.

## The generic pipeline (`lithokb/kc/task.py`)

A task supplies only what any tunable program has: a `TaskSpec` with
- parameters (range, default, a one-line description of what each does in the code, optional unit),
- metrics (a one-line description, optional unit),
- the objective as a function of the metrics,
- `evaluate(instance, params)`,
- training instances.

`lithokb/lab/tasks.py` defines two such tasks and names no knowledge-base symbol (a test enforces this).

1. **Grounding.** Candidates come from IDF-weighted overlap between each item's name and description and the
   vocabulary's names, labels and aliases. A model reads the descriptions and candidates twice, independently, and
   relates each item to one symbol: `same`, `increases`, `decreases` or `none`. A link is kept only when both
   readings agree and, for `same`, the item's unit has the symbol's dimension. Without a model, only exact
   name/alias matches are used.
2. **Vocabulary extension.** An item with no grounding becomes a task-local symbol. Its label is the item's
   description; its kind comes from its unit.
3. **Targeted reading.** The query planner turns the task into aspects with bilingual search terms (the corpus need
   not share the code's language). The best-matching documents are formalised with the extended vocabulary, by the
   usual read-then-write with independent readings.
4. **Text effects.** Signed paths, up to 3 edges, in the engine's fact base: stated effects, effects derived from
   laws, and their closure. Each predicate's sign comes from the core vocabulary. Paths that disagree give no sign.
   Measured objects are never read back as text.
5. **Measured effects.** Probes on the training instances: central differences in normalised parameter space, with
   sign agreement across instances as the confidence. Effects become knowledge objects with simulation evidence,
   checked by the same gate as text evidence.
6. **Objective derivative.** dS/dm by finite differences of the program's objective at the baseline metrics.
7. **Table.** dS/du_p = sum over m of dS/dm · dm/du_p.
8. **Audit.** Text effects are compared with measurement. A contradiction points at a grounding or a source.
9. **Instance-conditioned guidance.** For a new instance, the defaults are evaluated first (every strategy spends
   this evaluation). The training instances are weighted by how close their default-setting metrics are to the new
   instance's, and the effects are derived from the weighted instances. No features are designed: the program's own
   outputs describe the instance.

## Results

Grounding on the user's course corpus, with no per-task rules (glm-5.3-flash, about $0.001 per task):
- **ILT recipe.** Recovered the old hand mapping: step -> `learning_rate`, momentum -> `momentum_term`,
  tv -> `reg_weight`, both EPE metrics -> `EPE`. One wrong link remains: pw -> `w` (an evaluation-point weight).
- **Exposure settings.** na -> `NA`, EPE -> `EPE`. The sigma links were abstained (the readings disagreed);
  relative dose was rejected by the dimension gate.
- Before the "same" wording was tightened (one general sentence, not case rules), the readings agreed on wrong
  links such as pvb = `PW` and mrc = `mask_cost`. Agreement between readings does not catch systematic errors;
  the dimension gate and the measurement audit are the checks that do.

Text knowledge: after vocabulary extension and targeted reading of 5 documents per task ($0.07), the corpus yields
**no signed path from any parameter to any metric** for either task. The documents discuss the optimiser knobs only
through intermediate notions ("too large a learning rate causes oscillation", "momentum speeds up convergence"),
most of them confirmed by only one of three readings. All guidance below therefore comes from measurement. This
is a property of the corpus, reported rather than patched.

Benchmark (`experiments/task_binding/run.py`; budget 6 evaluations per layout; 12 layouts per set; p = exact
Wilcoxon signed-rank test, two-sided):

| Task / layouts | random | coordinate | guided (averaged) | guided (conditioned) |
|---|---|---|---|---|
| exposure, fresh clips | −17 % | −19 % | −12 %; loses to random 10/12 | **−26 %; wins 11/12 vs random and vs coordinate, p = 0.001 / 0.001** |
| exposure, hand-made test set | −28 % | −32 % | −30 %; loses to random 10/12 | **−45 %; wins 9/12 vs both, p = 0.04 / 0.004** |
| ILT recipe, fresh clips | −7 % | −25 % | −27 %; 10/12 vs random (p = 0.005), 6/12 vs coordinate (p = 0.91) | −26 %; 10/12 vs random (p = 0.003), 7/12 vs coordinate (p = 0.73) |
| ILT recipe, hand-made test set | −41 % | −48 % | **−63 %; 11/12 vs both, p = 0.001** | **−65 %; 11/12 vs both, p = 0.001** |

(Percentages: mean relative improvement over the defaults.)

Reading:
- **The generic pipeline reproduces the earlier ILT result without the hand-written bridge** on the hand-made test
  set, where it is significantly better than blind search.
- **On fresh, procedurally generated clips, ILT guidance only ties coordinate search.** The earlier claim does not
  generalise to every layout family: on these clips the defaults are already better and the gains are smaller.
- **Averaged knowledge can be worse than none** (exposure: the sign of the NA effect flips between layouts, so
  averaged knowledge leaves out the most important knob and spends the budget on a weak direction). **Knowledge
  conditioned on the instance** fixes this with no designed features, and it is the best or tied-best strategy in
  every row.

## Limits

- One simulator (scalar Abbe, threshold resist); two tasks; 12 layouts per set.
- The fresh clips were generated after the method was designed. They are held out from design, but come from one
  generator.
- Conditioning uses six training layouts; more training instances should sharpen it, which is not yet measured.
- The grounding still makes errors (pw -> `w`). Here they import no knowledge, because no text path exists, but in
  a richer corpus they would. The audit reports contradictions but does not yet cut the link automatically.
