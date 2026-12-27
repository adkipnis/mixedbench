# The pipeline

The steps that write the released files of `registry/` and `suite/`, each rerun when its input
changes. A step runs from the repository root as `uv run python -m pipeline.<step>`, and its
tests sit in `tests/pipeline/`.
The survey that found the sources and read their documented models is kept at the tag
[`survey-archive-4`](https://github.com/adkipnis/mixedbench/tree/survey-archive-4/survey), with
its method, its tools and its history.

## Steps

In run order:

| step | command | writes |
|---|---|---|
| merge | `uv run python -m pipeline.merge shards/<table>_<label>.csv ...` | `registry.csv`, `excluded.csv`, `types.csv`, `manifest.csv`, `duplicates.csv`, `dropped.csv`, `flat_verdicts.csv`, `flat_responses.csv`, `flat_types.csv` |
| fits | `sbatch pipeline/fits.sbatch`, then `uv run python -m pipeline.fits collect` | `fits.csv` |
| measure | `sbatch pipeline/measure.sbatch`, then `uv run python -m pipeline.measure collect` | the measured files, `quantiles.yaml`, `SUMMARY.md` |
| flat | `uv run python -m pipeline.flat` | `flat.csv`, `flat_columns.csv`, `flat_response_statistics.csv`, `quantiles.yaml`, `SUMMARY.md` |
| admit | `uv run python -m pipeline.admit` | `suite/1.1/candidates.csv`, `suite/1.1/refused.csv` |
| drive | `sbatch pipeline/drive.sbatch`, then `uv run python -m pipeline.drive collect` and `freeze` | `suite/1.1/references.csv`, `suite/1.1/problems.csv` |
| fetch | `uv run python -m pipeline.fetch`, weekly in CI | an issue per failing source |

The other modules serve the steps:

- **`schema.py`:** the columns of the files agents write, and their allowed values.
- **`frame.py`:** the frame, read from `sources.yaml`.
- **`copies.py`:** the pairs of registry tables that may be copies, which the merge flags.
- **`dimensions.py`, `columns.py`, `groups.py`, `pairs.py`, `responses.py`:** one per measured file.
- **`summarize.py`:** `quantiles.yaml` and `SUMMARY.md`, from `SUMMARY.template.md`.
- **`utils.py`:** the helpers that several measured files share.

## Unreleased files

The files a step reads but no release ships sit in `registry/` beside the released ones, outside
the wheel. Shards stay untracked in `shards/` until their merge, whose commit is their record,
and the run records stay in `fits/`, `measure/` and `references/`.

`candidates.csv`, every data object of the frame, written by the pull at the tag:

- Key `source`, `object`, in frame order.
- Columns `tier`, `source`, `pin`, `object`, `file`, `n_rows`, `n_cols` (blank without a
  DataFrame), dtype counts `n_numeric`, `n_categorical`, `n_string`, `n_other`, `reader`
  (`pyreadr` / `rdata` / `pandas` / `deparse`), `screen`, `capped`.
- `screen`: `no frame`, `under 3 rows`, `one column`, `no repeated column` (no column that
  could index groups), else `pass`. Discards went to `shards/excluded_prescreen.csv`, `no frame`
  as `unreadable format`, the rest as `no grouping structure`.
- `capped` is `yes` for passing objects the cap left out. Agents read the `pass`, uncapped rows.

The merge's files:

- An object is in the registry or the exclusions, never both; to re-file one, drop it first.
- `duplicates.csv`: key `source_a`, `object_a`, `source_b`, `object_b` in frame order, with
  `verdict` and `notes`. The merge flags (`flagged`) two registry objects that may be copies,
  by `copies.py`; a shard answers `same` or `different`. Confirmed groups fold
  into their first object in frame order (nlme before MEMSS), the others leave the registry.
- `dropped.csv`: key `source`, `object`; agent columns `source`, `object`, `reason`, plus
  `tier`. A dropped object leaves `registry.csv` and `excluded.csv` until a later shard re-files
  it. One the loader no longer enumerates is deleted from every file instead (#14).

`flat_screen.csv`, the second reading's worklist, written by the screen at the tag:

- Key `source`, `object`; one row per table of the flat frame in frame order, with `tier` and
  `stratum`: `read` where the pre-screen passed and an agent filed it, `prescreened` where the
  pre-screen stopped at `no repeated column`.
- `words`: the filing line's words that say wide, repeat, occasion or visit. `id_columns`: the
  columns that could index groups and are named like an id. `integer_columns`: those of more
  than ten integer levels, which flag nothing. Lists are `;`-separated; a prescreened table has
  none.
- `flagged`: `yes` where `words` or `id_columns` is not empty.
- The flat measurement refuses while the screen and the frame list different tables (#286).

The rest:

- **`flat_verdicts.csv`, `flat_responses.csv`:** the second reading's verdicts and the response
  reading's responses ([`docs/registry.md`](../docs/registry.md#the-flat-sample)).
- **`flat_agreement.csv`, `flat_response_agreement.csv`, `flat_response_recheck_agreement.csv`:**
  the share of each flat hand check that stood, per stratum.
- **`deposit_files.csv`:** every file the deposits of Tier D list, and why one was not pulled.
- **`practice_quantiles.yaml`:** the practice survey's `quantiles.yaml` (metabeta-v3), the
  practice column of `SUMMARY.md`.
