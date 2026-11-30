# Engineering principles of LithoKB (distilled from building and testing it)

Thirty principles, each with the evidence it came from. The evidence comes from the experiment report
(`experiment-2026-11-asml-glm.md`) and `knowledge-computation.md`. The tests named in the code comments
("observed: …") mark the failures behind them.

## A. Architecture and boundaries

1. **Files are the truth; everything else is derived and rebuildable.** Markdown with JSON-line frontmatter and
   JSONL, atomic writes with fsync, and a cross-process writer lock. There is no database and there are no
   vectors. The indexes, the PageIndex, the graph and the caches are rebuilt from files, and `fsck`, `doctor`
   and `refresh` keep them honest. Evidence: concurrent writers lost revisions until the fcntl lock was added;
   a test fails without the lock.
2. **Two layers, never mixed.** Sources are immutable and versioned. Compiled knowledge points back to exact
   lines of an exact version. Nothing generated ever overwrites a source.
3. **The language model proposes; deterministic code decides.** Grammar, vocabulary, dimensions, types,
   verbatim evidence and the engine's consistency check form the gate. Of 2026's neuro-symbolic systems, the
   ones with zero confident-wrong answers (Moxia, CPUNeSy) use the same split.
4. **One path for every model call, fully observable.** Every call runs through the same LangGraph CALL graph
   (invoke → step_down / backoff → finish). Prompt, response, reasoning, usage, cost, graph path and timing go to
   the trace, so any answer can be audited back to the exact prompts.
5. **Permissions are enforced in every interface, not only in the UI.** Readers see published content only.
   Evidence: the CLI once showed unpublished revisions to readers.

## B. Evidence and verification

6. **Every statement cites a verbatim quote, and a program checks it.** A citation that is not checked is
   decoration.
7. **The verifier is itself a measured component.** Its false negatives are bugs: list markers in the middle of a
   quote, stitched lines, table cells, a literal `\n`. Fixing them cut fuzzy matches from 30 to 7. Table cells
   may be stitched only within one row, and a test makes sure cells from different rows still fail.
8. **Noise is a defect too.** Evaluation runs filed 55 spurious "gap" issues until `answerable`
   (full / partial / none) replaced free-form gap reporting.
9. **Approval is a human act; the machine prepares it.** Proposals carry evidence and engine findings, and a
   reviewer decides. Any approval by the assistant is labelled provisional and recorded with its reasons.
10. **Scope is first-class and canonical.** Conditions such as technology or node travel with every value, law
    and effect; scopes that disagree are never combined. Scope keys are normalised: `{source: EUV}` and
    `{technology: EUV}` once looked compatible with each other's opposites.
11. **One name, one meaning.** The vocabulary grows only through validated additions. A new name may not collide
    with an existing alias, and re-declaring an existing symbol with a different meaning is rejected. Evidence:
    θ, a diffraction angle, was bound to θ, the lens acceptance angle, and the engine derived a spurious
    trade-off.

## C. Retrieval and answering

12. **Measure before optimising, and repeat every measurement.** Use golden questions, at least two repeats, and
    report ranges. One run is anecdotal: section recall alone varied 0.52–0.65 between repeats.
13. **Find the bottleneck by decomposing the metrics.** Key-point coverage was 0.95 while section recall was
    0.59, so retrieval was the bottleneck, not answering. For every missed point, ask whether it was not read or
    read but not written: 12 were not read, 15 were read but left out. The two need different fixes.
14. **Vocabulary mismatch is the main enemy of retrieval without vectors.** Splitting a question into aspects,
    each with bilingual search terms and its own search, lifted section recall from 0.59–0.69 to 0.80. Plans
    are cached per question.
15. **Treat outside ideas as hypotheses: read critically, map them onto what exists, test the smallest version,
    and decide by data.** Evidence forms and functional units from a 2026 paper were built and measured; they
    brought no gain here (form coverage was already 1.0), so form-aware navigation is opt-in.
16. **Completeness is a separate step with a visible price.** A "complete" node compares the draft with the
    entity items in the reading material and revises once. Key points rose to 0.95, and cost rose by about
    50 %; the trade-off is stated, not hidden.
17. **Caches are keyed on the entire state they depend on, and they behave correctly for every user.** The answer
    cache is keyed on cards, sources, PageIndex, topics, entities, the schema and computation objects. A cache
    hit for another user becomes that user's own run. Filter by user before applying a limit. Evidence: both
    were bugs found while recording the UI.

## D. Knowledge computation

18. **Knowledge that must be relied on becomes an expression.** Use a small strict grammar, no `eval`, and one
    canonical text. Dimensional analysis is the cheapest strong constraint: `DOF = k2·λ²/NA` is rejected
    outright.
19. **Symbols are typed entities, not words.** Each has a kind with a dimension, assumptions (positive, a
    range) and aliases in both languages. "Resolution" is the length R, and smaller is better; this one fact
    explains most of the misreadings.
20. **Mathematics is the external judge of language-model semantics.** The sign of a derivative decides stated
    directions: ∂R/∂λ = k1/NA > 0 caught the same misreading in every extraction pass. A model cannot check its
    own reading; a formula can.
21. **Unknown is not false, and contested is not true.** Use three-valued rules with strong negation. A rebuttal
    or opposite effects block a conclusion, and scopes never mix. The seven safety properties are tests, not
    promises.
22. **Every result carries its derivation down to quotes.** Proof trees let a human find what the system cannot:
    the θ conflation was spotted by reading one.
23. **Report gaps, do not fill them.** When no approved law links EPE to the mask, the chain rule says so instead
    of reciting a textbook chain.
24. **Be honest about where the value lies.** Computation lifted answer key points only from 0.947 to 0.963. Its
    value is checking knowledge, proved conclusions and precise interfaces (Evaluate, D, Chain, Check, TradeOffs),
    and it should be presented that way.

## E. Working with language models

25. **Reason first, format second.** A plain-language reading pass before the JSON pass fixed the misreading of
    a sentence that every one-pass extraction had got wrong. Direction accuracy rose from 0.50 to 0.86 and the
    yield doubled (the "Format Tax" finding, reproduced).
26. **Independent readings: disagreement signals ambiguity, but agreement does not prove correctness.** Without
    the reading pass, three readings agreed 3/3 on the wrong direction. In open-ended extraction, silence is not
    disagreement: 97 of 121 distinct objects appeared in only one of three readings. Keep unconfirmed objects
    with their agreement, and flag real conflicts as ambiguous.
27. **Parse model output defensively, and turn every observed malformation into a test.** Seen so far: keys
    nested in the wrong place, terms written into labels, vocabulary declared at the top level, line numbers as
    lists, leaf sections put under "expand", placeholder answers ("..."), and summaries without bodies.
28. **Runtime guards for real failure modes.**
    - A degenerate-output watchdog: a whitespace loop once ran to 32k tokens and took 249 s.
    - Per-stage output caps.
    - A reasoning step-down when the model thinks without answering, falling back to minimal reasoning when an
      endpoint refuses to disable it.
    - Transient-error backoff.
    - A concurrency limit (429) instead of an unbounded queue, and asynchronous questions with live progress.
29. **Cheap model, caching and incremental work.** A cost-effective model (glm-5.3-flash) handles everything.
    All derived work is cached by content hash and fingerprint, and only changed documents are processed.
    Formalising the whole corpus costs $0.02–0.14, and a full round of experiments stays under $1.

## F. Process

30. **Experiments are code, and negative results are results.** Every change gets an on/off comparison, cost,
    latency and a list of what is still missed. Failures are documented as carefully as successes: evidence
    forms, strict majority voting, constraints in the decoder. Behaviour is checked in the real interface
    (a Playwright walkthrough found two multi-user bugs), and a deterministic mock backend with failure hooks
    (watchdog, flaky, placeholder, degenerate) keeps the whole suite offline and repeatable.
