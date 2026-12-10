# Does computable knowledge improve ILT recipe optimisation? (2026-12)

> **Correction (2026-12-10) — read this first.** The bridge between the ILT code and the knowledge base in this
> experiment was hand-written: six mapping tables (recipe parameter -> symbol, metric -> symbol, corpus synonyms,
> extra vocabulary symbols such as `m_complexity` and `m_mrc`) and a copy of the score weights. The corpus facts
> behind "guided_text" could only be extracted because those symbols had been added by hand first. Run through the
> automatic binding (`kc.task`, `docs/task-binding.md`), the same corpus yields **no** signed path from any recipe
> parameter to any metric, so the "one corpus fact is enough" result does not stand as evidence for the corpus. The
> measured-knowledge result is reproduced by the generic pipeline; see `docs/task-binding.md`. The hand-written
> modules and the scripts below have been removed; the results files are kept as a record.

The question: can the knowledge system guide an engineering task — tuning the recipe of a pixel-based ILT optimiser —
and produce a measurable improvement that is attributable to its knowledge?

## Testbed (`lithokb/lab/`, numpy only)

**Simulator.**
- Imaging: partially coherent scalar Abbe imaging (ArF 193 nm, NA 1.35, annular source σ 0.6–0.9), paraxial defocus.
- Resist: threshold model.
- Gradient: the adjoint mask gradient, checked against finite differences.
- Physics checks:
  - The resolution limit is within 8 % of λ/(NA(1+σ)) for four settings.
  - A larger NA loses more to defocus.
  - The simulator therefore reproduces the corpus's Rayleigh and DOF laws independently.

**ILT.** Pixel ILT controlled by a recipe of nine parameters: step, momentum, iterations, mask steepness, resist steepness, TV weight, binarisation weight, process-window weight and its defocus.

**Metrics.** Measured on the binarised mask:
- EPE: sub-pixel, along edge normals;
- PV band: defocus ±40 nm × dose ±3 %;
- mask-rule violations;
- complexity.

**Score (lower is better).** mean|EPE| + 0.5·p95|EPE| + 0.5·PVB + 2·MRC/100 + 2·max(0, complexity − 1.5).

**Layouts.**
- Train: 6 layouts.
- Test: 12 unseen layouts in two sets (lines at several pitches, line ends, contacts, staggered contacts, elbows, comb, jog, mixed).

## Knowledge

1. **From the corpus (formalised by the pipeline, $0.01, verified quotes).** The pipeline extracted:
   - `decreases(reg_weight, m_complexity)` (lecture 14);
   - `increases(m_complexity, m_mrc)` (lecture 14);
   - `conflicts_with(EPE, m_complexity)` (lecture 14: "high accuracy vs complex masks");
   - iterations typically 20–100 (lecture 10).

   Computed from these, by sign composition and the trade-off: TV ↑ → complexity ↓, MRC ↓ (a two-step chain), EPE ↑. This is a single directional fact about one parameter.
2. **From simulation probes on the 6 train layouts (90 simulator runs, 38 s).**
   - Method: finite differences of every metric with respect to every recipe parameter, with sign agreement across layouts.
   - Storage: 16 reliable effects became knowledge objects with evidence of kind *simulation*, validated by the same gate as text evidence.
   - Agreement with the corpus: both corpus claims that could be tested agree with the measurements, including the two-step chain TV → MRC.
   - New finding: a trade-off the corpus does not state — TV raises the PV band.
3. **Computing with it.** By the chain rule over the score's definition, dScore/du_p = Σ_metric w · d metric / d u_p. The knowledge-guided search line-searches along −dScore/du and then refines the strongest parameters in their known beneficial direction. No evaluation is spent on probing directions on the new layout.

## Experiment

Every strategy gets 6 simulator evaluations per unseen test layout:
- **default:** the default recipe;
- **random:** random recipes, mean of 3 seeds;
- **coordinate:** blind coordinate search;
- **transfer:** the best recipe of a 150-run random search on the train layouts, applied unchanged ("remember a good recipe");
- **guided_text / guided_sim / guided_both:** knowledge-guided search with corpus knowledge only, simulation knowledge only, or both.

Correction recorded: the first run of guided_text was contaminated, because the corpus-effect reader also picked up the measured objects stored in the same knowledge base. It was fixed (only `source != measured`) and rerun; the numbers below are the corrected ones.

## Results (12 unseen layouts; paired tests over layouts)

| Strategy | Mean score | Median |
|---|---|---|
| default | 21.74 | 16.05 |
| coordinate (blind) | 11.72 | 7.77 |
| transfer (stored recipe) | 11.10 | 6.27 |
| random (blind) | 8.91 | 6.48 |
| guided_text (one corpus fact) | 6.22 | 6.00 |
| guided_both | **6.22** | **5.84** |

| Comparison | Wins | Mean relative improvement | Wilcoxon p (one-sided, exact) |
|---|---|---|---|
| guided_both vs default | 12/12 | +63.9 % | 0.0002 |
| guided_both vs coordinate | 11/12 | +24.2 % | 0.0012 |
| guided_both vs random | 10/12 (1 tie) | +16.6 % | 0.0010 |
| guided_both vs transfer | 9/12 | +13.8 % | 0.076 (not significant) |
| guided_text vs coordinate | 10/12 | +23.0 % | 0.0012 |
| guided_text vs random | 10/12 (1 tie) | +14.8 % | 0.0049 |
| guided_text vs transfer | 5/12 | +11.3 % | 0.43 (not significant) |

Reading:

- **Against blind search at equal budget, knowledge-guided tuning is significantly better** (p ≈ 0.001).
- **One fact computed from the corpus is already enough** to be significantly better than blind search.
- **The stored recipe (transfer) fails on layouts unlike the train set.** It scored 61.3 on 64 nm contacts (default: 22.1; the contacts vanish) and 9.7 on 80 nm lines (guided: 3.4). Knowledge of *how parameters act* transfers; a remembered recipe does not always.
- Against transfer, the average advantage (+14 %) is not significant over 12 layouts.

**LLM recipe agent (6 test layouts, 5 proposals each, glm-5.3-flash, $0.015 in total).**
- Results: without knowledge the mean best score was 7.44; with the knowledge pack (measured effects with magnitudes, corpus effects with quotes, typical ranges, computed score derivatives) it was **6.76 (−9 %)**, better on 5 of 6 layouts.
- Significance: not significant at this size (sign test p ≈ 0.11, one run per condition).
- The same knowledge executed deterministically by the guided search scored **6.45**, better than the model reasoning with it, and at no model cost.

## Limits

- Simulator: the imaging is scalar and paraxial, the resist is a threshold model, the cells are 1 µm periodic, and the ILT is a research-grade pixel optimiser. Absolute numbers are not those of a production flow; the comparison between strategies is the result.
- Score weights: the score's weights on rule violations and complexity make the TV/binarisation knowledge especially valuable. A different score would weight the knowledge differently; the method (chain rule over the score) adapts, the measured gain would change.
- Sample size: 12 test layouts and one simulator; the LLM experiment is small.
- Remaining work: probes at more than one operating point (effects are local); more layouts; a production simulator behind the same interface.

Reproduce (superseded): the scripts were removed with the hand-written binding (see git history); the generic replacement is `experiments/task_binding/run.py`. The corpus knowledge comes from a knowledge base formalised from the course documents, which is not in the repository. Results: `experiments/ilt_recipe/results_*.json`.
