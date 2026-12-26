"""flat.py measures the flat sample: the tables filed `no grouping structure` that the screen and
the second reading kept, measured beside the registry.
The screen and the hand checks that wrote flat_screen.csv and the agreement files ran at the tag
survey-archive-4.

pipeline:
---------
excluded.csv and candidates.csv
-> the frame: each flat table with its stratum               derive_frame
-> each frame table with its screen from flat_screen.csv     read_screen
-> the sample: the screened frame decided by the verdicts    FlatSample._select_sample
-> each sample table with its response, or none              FlatSample._select_responded
-> a named response's statistics, by its type                _measure_response
-> a table's sizes, design and column statistics             measure_table
-> flat.csv, flat_columns.csv, flat_response_statistics.csv  FlatSample.measure
-> quantiles.yaml and SUMMARY.md with the flat split         Summarizer.flush

Run from the repo root:

    uv run python -m pipeline.flat
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from mixedbench.contract import code_covariate, column_kind, count_width, drop_aliased
from mixedbench.datasets import Loader
from mixedbench.registry.row import read_csv, write_csv
from pipeline.columns import (
    COLUMN_STATISTICS,
    MEASURED_TYPES,
    UNDECLARED,
    declare,
    measure_max_abs_rho,
    measure_shape,
)
from pipeline.dimensions import compute_condition_index
from pipeline.frame import read_frame
from pipeline.responses import MARGINAL_COLUMNS, code_response, measure_response
from pipeline.schema import FLAT_RESPONSES, FLAT_VERDICTS, NOT_FLAT, Table

# =====================================================================================
# globals
# =====================================================================================
# the pre-screen's verdict -> the stratum of a table filed `no grouping structure`; a table
# stopped at `one column`, `under 3 rows` or `no frame` cannot be measured
STRATA = {'pass': 'read', 'no repeated column': 'prescreened'}
# flat_screen.csv: one row per frame table; a list of words or columns is `;`-separated
SCREEN_COLUMNS = (
    'source', 'object', 'tier', 'stratum', 'words', 'id_columns', 'integer_columns', 'flagged',
)  # fmt: skip
# flat.csv: one row per table of the flat sample, how it got in, its response, its sizes and
# its design
FLAT_COLUMNS = (
    'source', 'object', 'tier', 'stratum', 'basis', 'evidence', 'response', 'n_obs',
    'n_columns', 'n_continuous', 'n_binary', 'n_categorical', 'n_ordered', 'n_count',
    'n_id_columns', 'd_all', 'condition_all',
)  # fmt: skip
# flat_columns.csv: columns.csv's columns less those a registry row's model binds, and whether
# the column labels its rows
FLAT_COLUMN_COLUMNS = (
    'source', 'object', 'tier', 'column', 'type', 'K', 'id_column', 'missing_share',
    *COLUMN_STATISTICS,
)  # fmt: skip
# flat_response_statistics.csv: responses.csv's columns for each table that names a response,
# less the registry row's model index
FLAT_RESPONSE_STATISTIC_COLUMNS = ('source', 'object', 'tier', *MARGINAL_COLUMNS)


# =====================================================================================
# the frame and its screen: merged files -> frame -> screened frame
# =====================================================================================
def derive_frame(registry: Path) -> pd.DataFrame:
    """The exclusions filed `no grouping structure` joined to their candidates rows, with
    their stratum, in frame order."""
    excluded = read_csv(registry / 'excluded.csv')
    flat = excluded[excluded['reason'] == 'no grouping structure']
    candidates = read_csv(registry / 'candidates.csv')
    frame = candidates.merge(flat, on=['tier', 'source', 'object'])
    frame = frame[frame['screen'].isin(STRATA)].reset_index(drop=True)
    return frame.assign(stratum=frame['screen'].map(STRATA))


def read_screen(registry: Path) -> pd.DataFrame:
    """The frame with each table's screen from flat_screen.csv. Refuses, naming them, while
    the two list different tables: a merge can move a table in or out of the frame, and the
    screen then reruns at the tag survey-archive-4."""
    frame = derive_frame(registry)
    screen = read_csv(registry / 'flat_screen.csv')[list(SCREEN_COLUMNS)]
    keys = ['source', 'object', 'tier', 'stratum']
    screened = frame.merge(screen, on=keys, how='left', indicator=True)
    unscreened = screened[screened['_merge'] == 'left_only']
    _refuse_unread(unscreened, 'frame tables without a screen')
    listed = screen.merge(frame[keys], on=keys, how='left', indicator=True)
    outside = listed[listed['_merge'] == 'left_only']
    _refuse_unread(outside, 'screened tables outside the frame')
    return screened.drop(columns='_merge')


def _refuse_unread(unread: pd.DataFrame, waiting: str) -> None:
    """Refuses, naming them, the tables that wait for a reading."""
    if not unread.empty:
        names = '\n'.join(unread['source'] + ' ' + unread['object'])
        raise ValueError(f'{len(unread)} {waiting}:\n{names}')


# =====================================================================================
# a flat table: column types -> column statistics -> sizes -> design
# =====================================================================================
def measure_table(
    table: pd.DataFrame, declared: pd.DataFrame = UNDECLARED
) -> tuple[dict, list[dict]]:
    """A flat table's sizes and design statistics, and each column's statistics by the
    functions that measure the registry's. The design codes each column as the contract codes
    it, from the values as loaded, and the statistics read a declared column by its declared
    type and codes."""
    column_types = {c: column_kind(table[c]) for c in table.columns}
    recoded, declared_types = declare(table, declared)
    rho = measure_max_abs_rho(recoded, column_types)
    measured_types = column_types | declared_types
    columns, designed = [], []
    for column, (kind, levels) in measured_types.items():
        id_column = _is_id_column(recoded[column], kind, levels)
        typed = {
            'column': column,
            'type': kind,
            'K': levels,
            'id_column': 'yes' if id_column else 'no',
        }
        shape = measure_shape(recoded[column], kind) | {'max_abs_rho': rho[column]}
        columns.append(typed | shape)
        if not id_column:
            designed.append(column)
    sizes = _count_columns(table, column_types, measured_types, designed)
    return sizes | _measure_condition(table[designed]), columns


def _is_id_column(values: pd.Series, kind: str, levels: int | str) -> bool:
    """Whether a column labels its rows: a categorical whose present values are all
    distinct, a design column per row."""
    return kind == 'categorical' and levels == values.notna().sum()


def _count_columns(
    table: pd.DataFrame,
    column_types: dict[str, tuple],
    measured_types: dict[str, tuple],
    designed: list[str],
) -> dict:
    """Every row and column, the columns of each measured type, the id columns, and d_all over
    the designed columns as the contract codes them."""
    sizes = {'n_obs': len(table), 'n_columns': len(column_types)}
    kinds = [kind for kind, _ in measured_types.values()]
    for kind in MEASURED_TYPES:
        sizes[f'n_{kind}'] = kinds.count(kind)
    sizes['n_id_columns'] = len(column_types) - len(designed)
    sizes['d_all'] = int(sum(count_width(*column_types[c]) for c in designed))
    return sizes


def _measure_condition(table: pd.DataFrame) -> dict:
    """condition_all over the rows complete in every column: the intercept and each column
    coded as the contract codes it, a coded column the columns before it span dropped and a
    continuous one standardized as the contract's full regime standardizes it. Blank when no
    row is complete, `inf` when the coded columns outnumber the rows."""
    complete = table.dropna()
    if complete.empty:
        return {}
    kinds = {column: column_kind(complete[column]) for column in complete.columns}
    width = 1 + sum(count_width(*kind) for kind in kinds.values())  # with `Intercept`
    # singular by count; the widest table's contrasts alone take gigabytes, and its drop hours
    if width > len(complete):
        return {'condition_all': float('inf')}
    coded = {column: code_covariate(complete[column]) for column in complete.columns}
    kept, _ = drop_aliased(coded, len(complete))
    design = {'Intercept': pd.Series(1.0, index=complete.index)}
    for column, columns in kept.items():
        kind, _ = kinds[column]
        if kind == 'continuous' and columns:  # empty when dropped
            raw = columns[column]
            columns = {column: (raw - raw.mean()) / raw.std()}
        design |= columns
    return {'condition_all': compute_condition_index(pd.DataFrame(design))}


def _measure_response(table: pd.DataFrame, row: pd.Series, column_types: dict[str, tuple]) -> dict:
    """A named response measured as responses.csv measures a registry row's of its type,
    against every other column of its table."""
    response_type = row['response_type']
    values = code_response(table, row['response'], response_type, row['trials'])
    return measure_response(values, response_type, table, column_types)


# =====================================================================================
# the flat sample: screened frame -> sample -> the three flat files
# =====================================================================================
class FlatSample:
    def __init__(self, registry: Path, loader: Loader | None = None) -> None:
        self.registry = Path(registry)
        self.loader = loader or Loader(self.registry / 'cache')
        self.sources = read_frame(self.registry).sources

    def measure(self) -> None:
        """flat.csv and flat_columns.csv: every table of the flat sample, measured without its
        response; flat_response_statistics.csv: each named response, measured by its type.
        Refuses, naming them, while a flagged table has no verdict, a sample table no response or
        a named response no type."""
        tables, columns, responses = [], [], []
        declared = read_csv(self.registry / 'flat_types.csv')
        # the sample is in frame order, so each source's tables run together
        for source, rows in self._select_responded().groupby('source', sort=False):
            # a fresh loader per source drops the tables the last one parsed
            loader = Loader(self.loader.cache, self.loader.fetch)
            for _, row in rows.iterrows():
                table = loader.load(self.sources[source], row['object'])
                identity = {c: row[c] for c in ('source', 'object', 'tier')}
                response = row['response']
                own = (declared['source'] == source) & (declared['object'] == row['object'])
                covariate = declared['column'] != response
                covariates = table if response == 'none' else table.drop(columns=response)
                if response != 'none':
                    recoded, _ = declare(table, declared[own & covariate])
                    column_types = {c: column_kind(covariates[c]) for c in covariates.columns}
                    responses.append(identity | _measure_response(recoded, row, column_types))
                measured, measured_columns = measure_table(covariates, declared[own & covariate])
                how = {'stratum': row['stratum']} | self._find_basis(row) | {'response': response}
                tables.append(identity | how | measured)
                for column in measured_columns:
                    columns.append(identity | column)
        write_csv(pd.DataFrame(tables, columns=FLAT_COLUMNS), self.registry / 'flat.csv')
        flat_columns = pd.DataFrame(columns, columns=FLAT_COLUMN_COLUMNS)
        write_csv(flat_columns, self.registry / 'flat_columns.csv')
        statistics = pd.DataFrame(responses, columns=FLAT_RESPONSE_STATISTIC_COLUMNS)
        write_csv(statistics, self.registry / 'flat_response_statistics.csv')

    # ---------------------------------------------------------------------------------
    # pipeline: screened frame -> sample -> a table's rows of the flat files
    # ---------------------------------------------------------------------------------
    def _select_responded(self) -> pd.DataFrame:
        """The sample, refused while a table has no response, so that a blank never counts as
        named, or a named response no type. The merge refused a response its table lacks."""
        sample = self._select_sample()
        _refuse_unread(sample[sample['response'] == ''], 'sample tables without a response')
        untyped = (sample['response'] != 'none') & (sample['response_type'] == '')
        _refuse_unread(sample[untyped], 'named responses without a type')
        return sample

    def _select_sample(self) -> pd.DataFrame:
        """The screened frame's tables in the flat sample, each with its verdict and its response,
        blank where it has none: a verdict decides its table whatever the screen said; without
        one, a prescreened or unflagged table is in. A table the response reading found not flat
        is flagged as the screen's are."""
        verdicts = self._read_merged(FLAT_VERDICTS)
        responses = self._read_merged(FLAT_RESPONSES)
        responses = responses.rename(columns={'evidence': 'response_evidence'})
        screened = read_screen(self.registry).merge(verdicts, on=['source', 'object'], how='left')
        screened = screened.merge(responses, on=['source', 'object'], how='left').fillna('')
        found_not_flat = screened['response_evidence'].str.startswith(NOT_FLAT)
        flagged = (screened['flagged'] == 'yes') | found_not_flat
        unread = screened[flagged & (screened['verdict'] == '')]
        _refuse_unread(unread, 'flagged tables without a verdict')
        return screened[screened['verdict'].isin(['', 'flat'])]

    def _read_merged(self, table: Table) -> pd.DataFrame:
        """A merged table, in its agent columns."""
        return read_csv(self.registry / f'{table.name}.csv')[list(table.agent_columns)]

    @staticmethod
    def _find_basis(row: pd.Series) -> dict[str, str]:
        """How a sample table got in: the second reading's verdict, else the pre-screen's, else
        the first reading's filing line."""
        if row['verdict'] != '':
            return {'basis': 'second reading', 'evidence': row['evidence']}
        if row['stratum'] == 'prescreened':
            return {'basis': 'prescreen', 'evidence': row['screen']}
        return {'basis': 'first reading', 'evidence': row['detail']}


# =====================================================================================
# main
# =====================================================================================
# measures the flat sample and renders the summary with its flat split
ROOT = Path(__file__).resolve().parents[1]

if __name__ == '__main__':
    # imported here: summarize reads the screen through this module
    from pipeline.summarize import Summarizer

    FlatSample(ROOT / 'registry').measure()
    Summarizer(ROOT / 'registry').flush()
