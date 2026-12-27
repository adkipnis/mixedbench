---
status: accepted
date: 2026-10-24
---

# 0007 - The flat sample: the survey's own flat tables, measured like the registry

The registry holds grouped tables alone, so a generator's flat case, a table with no grouping
factor, has no real reference to be matched to, and the question whether grouped tables differ
from flat ones beyond the grouping factor has no data. The survey already read the flat tables
that the registry's sources ship beside their grouped ones and filed them as `no grouping
structure`. This ADR makes them the flat sample: the same frame, the same statistics, beside
the registry. Grilled on 2026-10-24 ([#72](https://github.com/adkipnis/mixedbench/issues/72)).

**Purpose.**

- Decision: the flat sample is the reference a generator's flat case is matched to, the first
  and simplest case of matching a generator to real tables; the differences between flat and
  grouped tables are a finding reported beside it, never the reason for the sample's design.
- Why: a match on flat tables is the proof of concept before the grouped case, and a later
  consumer (a survival generator) matches its flat case the same way.

**The frame.**

- Decision: every object the survey filed `no grouping structure`, in two strata: the tables the
  pre-screen passed and a reading agent filed, and the tables the pre-screen stopped at `no
  repeated column` (no column with a repeated value that could index groups) with at least
  three rows and two columns. Objects stopped at `one column` or `under 3 rows` stay out.
- Why the survey's own frame: the same sources, pins, loader, license terms and reading brief
  as the registry's rows, so the only difference between a flat table and a registry row is
  that no documented model has a random effect; nothing is gathered.
- Rejected: an outside repository (OpenML, UCI, a curated list such as TabArena's) minus its
  overlap with the registry. Those tables were curated for supervised learning, one target
  column and thousands of rows, so a difference to the registry would mix flat against grouped
  with benchmark against statistics source; and the frame would need its own reading and
  license pass. Open repositories are in the frame already, as one tier.
- Rejected: the pre-screened stratum alone. Its tables have no categorical column by
  construction (every column is constant or all-unique), so the sample's type mix would be an
  artifact of the pre-screen.

**Comparable.**

- Decision: the whole frame, unmatched; `source` and `tier` are kept per table, so a comparison
  within the sources that also have a registry row, or per tier, is a filter.
- Why: sizes, the type mix and the number of levels are among the dimensions the finding asks
  about, so matching on them would decide the answer before the comparison.
- Rejected: matching on rows and columns; a paired-by-source definition, which is the filter.

**Flat, and the bar.**

- Decision: a table is flat when no documented model fits it with a random effect and no column
  indexes a unit the rows repeat within. Grouped data stored wide, with its repeated measures as
  columns, is not flat but grouped data the registry lacks a long form of.
- Decision: a mechanical screen flags a read table whose filing says wide, repeated, occasion or
  visit, or that holds a column with repeated values and an id-like name or many integer levels.
  The flagged tables get a second reading with one verdict each, `flat`, `wide` or `hidden
  grouping`; the unflagged ones stand on their first reading. A seeded hand sample of 50 tables
  across both strata is checked at the source, and the share that stood is the sample's bar,
  recorded as the registry's hand samples are.
- Why not a second reading of every table: the first reading asked the flatness question, and
  its filing lines carry the evidence; the two oversight cases are the ones the screen flags.
- Decision: a `hidden grouping` verdict re-files the table through the survey's normal path, a
  dropped shard and a registry shard, so the registry gains rows and the fits pass runs on them
  before the release. A `wide` verdict leaves the table out of the sample and on a list that
  opens an issue for a long form, since the manifest names one file per object and the loader
  has no reshape; the reshape is its own decision.

**The statistics.**

- Decision: ADR 0006's per-column statistics unchanged, computed by the same functions over every
  column and every row of a flat table, with the sizes (rows, columns, the type mix, K) and, per
  table, `d_all` and `condition_all` as `dimensions.csv` defines them over every measured
  column. No response, no `in_model`, no fit.
- Why no new statistic: a statistic the registry lacks cannot be compared.
- Decision: a census of the frame, never a draw; the frame's size is the sample's size, and the
  draw is only the hand sample.

**Files, summary and release.**

- Decision: two files beside the registry, written by script from the survey's files (the
  candidates' screen, the exclusions' reason, the verdict shard), never by hand: `flat.csv`, one
  row per flat table with the basis and evidence that put it in, its sizes, `d_all` and
  `condition_all`; and
  `flat_columns.csv`, the per-column statistics with `columns.csv`'s columns less the ones a
  model binds (`model_index`, `in_model`, `level`, `constant_within`).
- Rejected: a `sample` column in `columns.csv` and `dimensions.csv`, which would make every
  reader of the registry filter on every read, the registry being defined over grouped tables.
- Decision: every statistic both samples share keeps its axis in `quantiles.yaml` under `axes`
  and gains a `flat` split beside `pooled`, the tiers and `without agridat`; `SUMMARY.md`'s
  tables gain a `flat` row. The size axes they share are `n_obs`, every row of a flat table,
  and `d_all`.
- Why: one home per statistic, and the comparison is visible in the summary without a notebook;
  MetaBeta's contract test pins the file's top-level keys, which stay as they are.
- Decision: the comparison for the paper is an experiment, `experiments/flat/`, committed with
  its outputs. Its unit is the table, one value per statistic (its median over columns, its type
  shares), with a two-sample test and an effect size per statistic; `SUMMARY.md` keeps the
  registry's per-column pooling.
- Why the table: the question is whether tables differ, and one table of the frame has 26 441
  columns. Rejected: a cap on that table, a rule with no witness.
- Decision: the sample ships as a registry patch release, with the re-filed rows and their fits,
  before a generator's flat case is matched to it.

## Amendment 2026-10-24: the screen's rules ([#72](https://github.com/adkipnis/mixedbench/issues/72))

- Decision: the mechanical screen flags a read table on two rules, a filing line that says wide,
  repeated, occasion or visit, or a column with repeated values and an id-like name; a column of
  many repeated integer levels flags nothing. The tables only that rule would have flagged are a
  stratum of the hand sample of 50, so the sample tests the rule; a share under the bar brings
  the rule back and its tables get the second reading.
- Why: a prototype of the three rules over the 842 read tables flagged 219 by the filing line, 211
  by an id-like name, 362 by either, and 572 by the integer rule alone, which caught field
  coordinates (`row`, `col`) and counts; with it the targeted second reading would be a second
  pass over 677 tables.

## Amendment 2026-10-24: duplicates, and grouped tables the registry leaves out ([#118](https://github.com/adkipnis/mixedbench/issues/118))

- Decision: a frame table that copies another frame table or a registry object leaves the frame
  as `derived or duplicated table`, before the release, and the copy kept is the registry
  object, else the first in frame order. A script settles copies with equal columns and values,
  row order ignored, and a reading agent the rest of the tables that share the merge's
  duplicate signature.
- Why: a census counts each table once, and a copy of a registry object would count a grouped
  table as flat.
- Decision: a table both wide and grouped is `wide`, since its long form is the table the
  registry would hold.
- Decision: a `hidden grouping` whose only repeated unit is a wave that a documented model fits
  as fixed or separately per wave keeps its exclusion, out of the sample and with no registry
  row (GSSvocab).
- Why: its rows repeat within waves, so it is not flat, but the registry's reading rules leave
  such a wave out.

## Amendment 2026-10-25: the response ([#130](https://github.com/adkipnis/mixedbench/issues/130))

- Decision: a reading names each flat table's response, the outcome of its first documented
  model, or `none` when no model is documented, the outcomes are analyzed jointly (e.g. PCA)
  or the outcome is no column of the table. A response is never inferred, and a binomial
  trials column stays a column.
- Decision: the response leaves `flat_columns.csv` and every count and design statistic of
  `flat.csv`, `max_abs_rho` included, as a registry row's response leaves `columns.csv` and
  `dimensions.csv`. This replaces "no response" under the statistics.
- Why: `columns.csv` measures a registry row's covariates alone, so a flat table's response
  would count as a covariate in the comparison. If every flat table's response were
  continuous, the rank-biserial r of the continuous share would move from −0.45 to −0.34.
- Why none is inferred: the registry's reading infers a response because a grouped table
  needs a model to fit, but a flat table without a model has no outcome to leave out.
- Decision: a seeded hand sample of 25 tables (seed 3), stratified by whether the reading
  named a response, checks it at ADR 0002's bar of 0.8 per stratum.
- Rejected: leaving out the trials and `ignore` columns (ids, weights, alternate responses) as
  the registry does, which would turn the response reading into a registry reading.
- Decision: a table's documentation is its help page, then the files its source ships at its
  pin (example and chapter scripts, vignettes, notebooks, Stan programs, a deposit's code); a
  model recalled from a book those files do not hold is none. Without a model, an outcome the
  documentation names in words is the response: a column it calls the response or the outcome,
  or the quantity it says an analysis of the table relates to the other columns. A model
  fitted on a subset, a renaming or a re-export of the table's rows documents the table, and a
  fit of one column's distribution has that column as its outcome; test code documents nothing.
- Why: the first reading pass split on both, runs that read only the help page against runs
  that read the Stan programs and scripts beside it, and runs that named a column the page calls
  the response against runs that wrote `none`; the registry's readings of Stan data read the
  program too.
- Decision: the material a source's authors or publisher wrote, wherever it is hosted (a
  documentation site, a book's companion page, published book code, course scripts) and cited
  by URL, documents a table after its source's files; nobody else's analysis does. The `none`
  tables of the book- and site-documented sources of Tiers T, O and E are read again for it, and
  a second check of 15 `none` tables the first check did not draw (seed 4) holds that stratum
  to the bar.
- Why: the response check's `none` stratum stood at 0.733 (11 of 15), and three of its four
  misses rested on such material outside the pinned files; the eight `none` tables of CRAN
  packages it drew all stood, so their shipped files stay their documentation.

## Amendment 2026-10-25: the wide tables ([#129](https://github.com/adkipnis/mixedbench/issues/129))

- Decision: a table whose response reading opens with `NOT FLAT:` is flagged like the screen's
  tables and gets the second reading, whose verdict decides; the response reading judges no
  table.
- Why: the response reading found 35 tables the screen never flagged not flat (24 wide, 11
  hidden grouping), 16 of them prescreened, so its prompt, not built for the question, was their
  only reading of it.
- Decision: a wide table whose stacked repeated measures all occur in a registry object, as an
  equal multiset or as equal patterns per unit once a frequency weight is expanded, is a copy of
  that object and leaves the frame as `derived or duplicated table`; a subset counts. A wide
  table that differs from the object in one value or in its scale stays `wide`.
- Why: a census counts each table once, and 16 of the 140 wide tables hold no observation the
  registry lacks (fitzmaurice's `dental.dta` is nlme's `Orthodont`).
- Decision: a wide table whose long twin is excluded as simulated shares the exclusion.
- Decision: the loader gains a declared stack of a table's repeated columns in a registry pass of
  its own, after this sample ships; until then a wide table stays out of the registry and out of
  the sample.
- Why: of the 140 wide tables, 105 have a long form only by a reshape, about 27 of them with a
  documented grouped model; 4 have it only in another file (two simulated, one spread over 49
  files, one whose unit lives inside an id string), and 11 have none. The tables a reshape adds
  are short, balanced designs, so the census owes them, but the pass (where the stack lives, a
  reading of each table's stack, a hand sample, fits) outweighs what is left of this sample and
  changes none of its tables.
- Rejected: no reshape ever, which leaves out every grouped table a source stores wide; the
  reshape before this sample ships.

## Amendment 2026-10-28: the response's type and marginal ([#143](https://github.com/adkipnis/mixedbench/issues/143))

- Decision: the response reading records a named response's `response_type`, and a binomial
  one's `trials`, as a registry row records them, and the merge checks them against the column
  as it checks a registry row's. A typing pass read them for the sample's named responses from
  each table's recorded evidence and help page.
- Why the read type: on the registry, the loaded column's kind matches the type the reading
  gave on 634 of 692 rows, and 37 of the misses are ordinal responses that load as integers. A
  rule that calls an integer of at most ten levels ordinal catches those but mislabels 32
  counts and measurements, which gains five rows.
- Decision: `flat_response_statistics.csv` measures each named response by the functions that
  measure a registry row's into `responses.csv`, its `max_abs_rho` against every other column
  of the table. Its statistics give the `response_` axes their `flat` blocks.
- Why the name: `survey/flat_responses.csv` holds the readings, and one folder serving as both
  the registry and the survey, as in the merge's tests, would hold one file for the two.
- Decision: a response whose column fails its type's check as it loads is `none` until the
  loader reads it (`marketing.csv`'s `sales`, written with decimal commas,
  [#144](https://github.com/adkipnis/mixedbench/issues/144)). Successes stored beside their
  failures without a trials column are `count`, as `faraway · soybean` is in the registry.
- Rejected: a hand check of the types, since the merge refuses a type its column contradicts,
  and only an ordinal response read as a count or a measurement changes how it is measured.

## Amendment 2026-11-05: #162's flat tables ([#170](https://github.com/adkipnis/mixedbench/issues/170))

- Decision: a `hidden grouping` whose repeated unit holds one value of the response throughout,
  or a lookup table with no response whose rows repeat within a unit, keeps its exclusion, out
  of the sample with no registry row, as a fixed wave does.
- Why: its rows repeat within a unit, so it is not flat, but the registry's one-label and
  lookup rules file it `no grouping structure`.
- Decision: a corrected edition of a table (a few cells revised) copies it, and a table whose
  rows another frame table or registry object holds leaves for that superset, as a registry
  copy does (#168).
- Decision: a column the source names as the outcome (`response`, `depvar`) names the response
  of a table with no documented model, since the name is the source's statement, not a reading
  of the values.

## Amendment 2026-11-06: the stack ([#129](https://github.com/adkipnis/mixedbench/issues/129))

- Decision: every wide table whose long form is a reshape of its own columns is stacked and read
  through the registry's path, which files its long form's rows or excludes it under the
  registry's reasons. A model a reader proposes is marked so, as on any table.
- Why: the registry is a census of grouped tables, and 369 of its 1,077 rows already rest on a
  proposed model.
- Rejected: only the tables whose documentation fits a grouped model to the long form, or any
  documented model, a rule the registry applies to no other table.
- Decision: a wide table with no long form, or with one only in another file, is excluded as
  `wide without a long form`, since `no grouping structure` is false for grouped data.
- Decision: a table is one loaded object or the long form its stack makes of it, and a problem
  id keeps the object's name. The stack is a `stack` column of `registry.csv` beside `types`,
  on each model row of the table, and the merge refuses a table whose rows disagree on it.
- Why: the reading that writes a row writes its stack, so a hand sample checks both in one
  place. `types` already declares what a file cannot carry, and the manifest stays the list of
  the file to fetch, so an object name returns one table with or without it.
- Rejected: the manifest, whose loader would return the long form under the name the survey's
  loader returns the wide table for; a file of its own keyed by table, a second place a reader
  of a row would look.
- Decision: a stack lists the columns that repeat each measure in occasion order, the occasion
  column with one value per position (the documentation's, else the column names'), and the
  unit column, an existing one or a new one that numbers the wide rows. Every other column
  repeats to each occasion, and a column may sit in two measures, as a dyad's ids swap between
  its two directions. A row with a missing measure stays, for the contract to drop. A measure
  absent at one occasion waits for a table that needs it.
- Decision: the loader stacks with pandas' `lreshape`, the stack's fields named after the
  arguments of R's `stats::reshape(direction = 'long')`, and the package stays without R
  (ADR 0003).
- Why: an established routine over explicit column lists, onto which a source's own R or Stata
  reshape maps one to one.
- Decision: an agent reads each table's stack and its long form's row in one pass, from the help
  page and the reshape code the source ships (`reshape long`, `pivot_longer`, `melt`). Rows are
  verified as ADR 0002 says, and a seeded hand sample of 20 stacked tables, stratified by
  published and proposed model, checks the stack and the row at ADR 0002's bar of 0.8.
- Why a reading, not a rule on column names: a rule misses `bdi.pre` to `bdi.8m`, arms stored as
  `rc`, `nc`, `rt` and `nt`, and the occasions' values, which only the documentation states.
- Decision: a long form passes the merge's duplicate and copy checks as any table does (#168),
  so the copy rules decide an inexact twin of a registry object.

## Amendment 2026-12-26: counts and rating scales declared ([#305](https://github.com/adkipnis/mixedbench/issues/305))

- Decision: a reading declares each flat table's count columns and rating scales from its
  documentation into `flat_types.csv`, one row per declared column, `count` or `ordered`. A count
  is a column the documentation describes as a number of events, items or individuals,
  population totals included. A rating scale is a single item on a scale the documentation
  names, of at most ten levels, ordered by its values, and so is an ordered category the
  documentation names level by level (an education level, a genotype by its allele copies). A
  measurement in whole units, a summed score, a date and an id keep their loaded type.
- Decision: a declared column's row lists its missing codes, read as ADR 0003's amendment of
  2026-11-23 reads a registry row's.
- Why: a survey's 1-to-5 item that writes 9 for "don't know" would otherwise order the code as
  its top level.
- Why: of 60 whole, non-negative columns read by hand, 23 are counts, 22 measurements in whole
  units, 8 ratings or scores and 7 dates or ids, and a minimum of 0 marks 10 of the counts and 7
  of the others, so no rule on the values tells them apart.
- Decision: `count` is a type of the measurement, not of the contract. ADR 0001's typing rule,
  the `types` column and every contract hash stay as they are.
- Why: brms, lme4, TabPFN and GPBoost read a count covariate as a number, and the contract codes
  it as one slope and z-scores it, so a contract type would change nothing a method sees.
- Why a measurement in whole units is no count: a count's dispersion, its variance over its
  mean, is 1 under a Poisson because its unit is one event, while a measurement's moves with its
  unit.
- Decision: `flat.csv`, `flat_columns.csv`, `quantiles.yaml` and `SUMMARY.md` keep the loaded
  types until the registry declares its own columns
  ([#306](https://github.com/adkipnis/mixedbench/issues/306)), and both samples are then remeasured
  in one pass.
- Why: the registry types its counts and its ratings stored as numbers continuous too, so a flat
  sample typed alone would compare types the registry cannot show.
- Rejected: the declared types in `flat_columns.csv` now, with the comparison mapping them back
  to continuous, code the registry's pass would remove again; `count` in the contract's `Kind`.

## Amendment 2026-12-26: the registry's declared types ([#306](https://github.com/adkipnis/mixedbench/issues/306))

- Decision: a reading declares the registry's counts and rating scales by the flat sample's rules
  into `types.csv`, one row per column of a registry table as its first registry row loads it,
  apart from the rows' `types`.
- Why apart from `types`: an ordered column there codes a rating as contrasts and moves its hash.
- Decision: both files list in `zero` the codes a count writes for none, which the measurement
  reads as 0.
- Why: BRFSS writes 88 for "none" in its counts of days, which would otherwise read as 88 days.
- Decision: the measured files type a declared column by its declaration and measure it by its
  type, a count as a continuous column. `d_all`, `condition_all` and the dimensions code it as
  the contract does, and a column a registry row types as a category keeps the row's type.
- Why: a declared type is the measurement's alone, so the design the contract builds stays the
  one measured.
