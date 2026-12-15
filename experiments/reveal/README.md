# Reveal fits

How does a mixed model's prediction for a held group move as the group's first rows arrive?
brms and lme4 fit the rows each fold of the `reveal` and `groups` regimes shows, and predict the
rows it holds out ([#294](https://github.com/adkipnis/mixedbench/issues/294)).
The scores follow in a study of their own.

## Setup

- **Folds:** each of the five of the `groups` regime at level 0, and each reveal batch.
- **Levels:** per batch, 0 and each level up to the first that shows every own row of its largest
  group, since a level above it shows no new row.
- **Empty batch:** level 0 alone, where no group of the batch keeps an own row.
- **Replications:** one fit at level 0, which sees no own row, and at a level that shows every own
  row of the batch's largest group, since their order changes neither; one per replication at each
  level between.
- **Rows:** a fit sees `Problem.standardized(regime, fold, level, replication)`, and predicts
  `Problem.held(regime, fold)` at level 0 and its test rows above it.
- **brms:** the reference runs' ladder and bar ([ADR 0004](../../docs/adr/0004-reference-sampler.md)),
  the task's seed, and a cap per fit of three times its task's reference seconds, and at least
  10 minutes.
- **lme4:** at its pin, the same rows and formula, and a limit of an hour per fit, on the
  gaussian, bernoulli and poisson tasks.
- **Tasks:** one `suite.select` call per fitter, recorded in the setup.
- **Timing run:** the eleven light tasks of
  [#295's proof](https://github.com/adkipnis/mixedbench/issues/295) at the runner's cap, and lme4
  on the seven it fits, at 39c0751. It set the cap's floor
  ([ADR 0004](../../docs/adr/0004-reference-sampler.md)).

## Steps

From the repository root, a study per fitter in a directory of its own (`<dir>`):

```
uv run python experiments/reveal/run.py plan <dir> --fitter brms --ids <id> ...
uv run python experiments/reveal/run.py plan <dir> --fitter lme4 --select '{"family": ["gaussian", "bernoulli", "poisson"]}'
sbatch --array=0-<n - 1> ... experiments/reveal/run.sbatch <dir> [--stride <n>]
uv run python experiments/reveal/run.py collect <dir>
```

`plan --batches <n> --top <level> --replications <n>` plans a subset: the first reveal batches,
the levels up to a top one and the first replications of each, recorded in the setup.
`plan` refuses to replace a setup that differs, and `run` refuses code at another commit than the
setup's. A rerun skips the fits with a record, so the elements `collect` lists go back as they are.

## Files

In a study's directory:

- **`setup.json`:** the fitter, the commit, the pins, the tasks, the subset, and per element its
  fits and cap.
- **`<id hash>/<regime>-<fold>/<level>-<replication>/run.json`:** a fit's record, written last.
- **`predictions.parquet`:** beside it, brms's `chain`, `draw` and 4,000 draws per predicted row, named
  by the row's index in the task's table; lme4's `row`, `eta` and `mu`.
- **`modes.parquet`:** lme4's conditional mode and sd per factor, column and group of the
  predicted rows, named by their aliases, which run.json lists.
- **`R.log`:** beside it, R's log of the fit.
- **`<id hash>/<regime>-<fold>/program/`:** brms's program, compiled once per fold.
- **`records.jsonl`:** every record as a line, with the study's fitter and commit.

The draws stay in the cluster's cache.
The timing run's records are `timing-brms.jsonl` and `timing-lme4.jsonl` here.
