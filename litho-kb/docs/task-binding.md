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

RESULTS_PLACEHOLDER
