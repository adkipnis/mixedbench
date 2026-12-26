"""columns.py measures columns.csv: a row per covariate column of a registry row.

pipeline:
---------
a table and its declared columns
-> the codes read, each declared column's type                  declare
a measurer
-> each column's largest rank correlation                       measure_max_abs_rho
-> its type, level and membership                               measure_column
-> its missing share and the quirk statistics its kind defines  measure_shape
"""

from __future__ import annotations

import itertools
from typing import TYPE_CHECKING, get_args

import numpy as np
import pandas as pd
from mixedbench.contract import Kind, order_levels
from mixedbench.registry.row import split_list
from pipeline.schema import IDENTITY

if TYPE_CHECKING:  # only a type: measure.py imports this module
    from pipeline.measure import Measurer

# =====================================================================================
# globals
# =====================================================================================
COLUMN_STATISTICS = (
    'skewness', 'excess_kurtosis', 'outlier_share', 'zero_share', 'min_share', 'max_share',
    'unique_share', 'rare_level_share', 'max_abs_rho',
)  # fmt: skip
COLUMN_COLUMNS = (
    *IDENTITY, 'column', 'type', 'K', 'level', 'constant_within', 'missing_share', 'in_model',
    *COLUMN_STATISTICS,
)  # fmt: skip
# a column's types in the measured files: the contract's kinds and a declared count
MEASURED_TYPES = (*get_args(Kind), 'count')
# a table's rows of types.csv or flat_types.csv where it declares none
UNDECLARED = pd.DataFrame(columns=['column', 'type', 'missing', 'zero'])


# =====================================================================================
# declared columns: a table's counts and ordered scales its documentation declares
# =====================================================================================
def declare(table: pd.DataFrame, declared: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, tuple]]:
    """The table with each declared column's missing codes read as missing and a count's zero
    codes as 0, and each declared column's type and levels. A declaration retypes only a column
    the table holds as numbers, since a registry row may type one as a category for its model."""
    recoded = table.copy(deep=False)  # the columns are replaced, never written into
    types = {}
    for row in declared.itertuples():
        values = table[row.column]
        if not pd.api.types.is_numeric_dtype(values):
            continue
        missing = [float(code) for code in split_list(row.missing)]
        zero = [float(code) for code in split_list(row.zero)]
        values = values.mask(values.isin(missing)).mask(values.isin(zero), 0)
        recoded[row.column] = values
        levels = values.nunique() if row.type == 'ordered' else ''
        types[row.column] = (row.type, levels)
    return recoded, types


# =====================================================================================
# columns.csv: rank correlations -> type and level -> missing share and quirk statistics
# =====================================================================================
def measure(measurer: Measurer) -> list[dict]:
    rho = measure_max_abs_rho(measurer.table, measurer.column_types)
    columns = []
    for column in measurer.column_names:
        key = {'column': column}
        measured = measure_column(measurer, column) | {'max_abs_rho': rho[column]}
        columns.append(measurer.identity | key | measured)
    return columns


def measure_max_abs_rho(table: pd.DataFrame, column_types: dict[str, tuple]) -> pd.Series:
    """Each typed column's largest |Spearman| with another, pairwise complete. A categorical
    column has no order to rank, so it takes no part. Blank with no partner or when constant."""
    ranked = _code_ranked(table, column_types)
    codes = ranked.to_numpy(dtype=float)  # (n, d)
    observed = np.isfinite(codes)  # (n, d); pandas leaves an infinity out too
    largest = np.full(codes.shape[1], np.nan)  # (d,), nan only without a partner
    # a pair ranks over the rows both columns observe, so columns observing the same rows rank
    # together, and each pair of their patterns takes one matrix product, not one per pair;
    # positions, not labels, since a table may hold hundreds of patterns
    for a, b in itertools.combinations_with_replacement(_group_by_pattern(observed), 2):
        rows = observed[:, a[0]] & observed[:, b[0]]  # (n,)
        rho = _rank_correlations(codes[np.ix_(rows, a)], codes[np.ix_(rows, b)])  # (|a|, |b|)
        if a is b:
            np.fill_diagonal(rho, np.nan)  # a column is no partner of itself
        largest[a] = np.fmax(largest[a], np.fmax.reduce(rho, axis=1, initial=np.nan))
        largest[b] = np.fmax(largest[b], np.fmax.reduce(rho, axis=0, initial=np.nan))
    return pd.Series(largest, index=ranked.columns).round(4).reindex(list(column_types))


def _code_ranked(table: pd.DataFrame, column_types: dict[str, tuple]) -> pd.DataFrame:
    """The typed columns that have an order to rank, each coded by its kind."""
    ranked = {}
    for column, (kind, _) in column_types.items():
        if kind != 'categorical':
            ranked[column] = code_column(table[column], kind)
    return pd.DataFrame(ranked, index=table.index)


def _group_by_pattern(observed: np.ndarray) -> list[list[int]]:
    """The column positions by the rows they observe, one list per pattern of gaps."""
    patterns = {}
    for position in range(observed.shape[1]):
        pattern = np.packbits(observed[:, position]).tobytes()  # eight rows a byte
        patterns.setdefault(pattern, []).append(position)
    return list(patterns.values())


def _rank_correlations(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """|Spearman| of each column of x with each of y over their rows, as pandas computes it:
    Pearson's r of average ranks, centered on their mean, (n + 1) / 2. Blank where constant."""
    middle = (len(x) + 1) / 2
    ranks_x = pd.DataFrame(x).rank().to_numpy() - middle  # (n, |x|)
    ranks_y = pd.DataFrame(y).rank().to_numpy() - middle  # (n, |y|)
    rho = ranks_x.T @ ranks_y  # (|x|, |y|)
    # pandas' divisor, sqrt(sxx * syy), applied in place: a flat table's |x| reaches the tens of
    # thousands
    divisor = np.outer((ranks_x**2).sum(axis=0), (ranks_y**2).sum(axis=0))  # (|x|, |y|)
    np.sqrt(divisor, out=divisor)
    with np.errstate(divide='ignore', invalid='ignore'):  # 0 / 0 for a constant column
        rho /= divisor
    return np.abs(rho, out=rho)


def measure_max_abs_rho_against(
    values: pd.Series, kind: str, table: pd.DataFrame, column_types: dict[str, tuple]
) -> float:
    """A column's largest |Spearman| with a typed column of the table, pairwise complete, as
    measure_max_abs_rho ranks it, but without the pairs of the typed columns among themselves.
    Blank for a categorical column, with no partner or when constant."""
    if kind == 'categorical':
        return float('nan')
    ranked = code_column(values.reindex(table.index), kind).to_numpy(dtype=float)  # (n,)
    codes = _code_ranked(table, column_types).to_numpy(dtype=float)  # (n, d)
    observed = np.isfinite(codes)  # (n, d)
    largest = np.nan
    for group in _group_by_pattern(observed):
        rows = np.isfinite(ranked) & observed[:, group[0]]  # (n,)
        rho = _rank_correlations(ranked[rows, None], codes[np.ix_(rows, group)])  # (1, |group|)
        largest = np.fmax(largest, np.fmax.reduce(rho, axis=None, initial=np.nan))
    return float(np.round(largest, 4))  # numpy's rounding, as measure_max_abs_rho's


def code_column(values: pd.Series, kind: str) -> pd.Series:
    """A continuous column as loaded, a binary or ordered one by the codes of its present
    levels in the contract's order. A missing value stays missing."""
    if kind == 'continuous':
        return values.astype(float)
    codes = values.astype(pd.CategoricalDtype(order_levels(values))).cat.codes
    return codes.where(codes >= 0)  # -1 codes a missing value


def measure_column(measurer: Measurer, column: str) -> dict:
    values = measurer.table[column]
    kind, levels = measurer.measured_types[column]
    constant_within = [g for g in measurer.grouping_factors if column in measurer.group_level[g]]
    return {
        'type': kind,
        'K': levels,
        'level': 'group' if constant_within else 'within',
        'constant_within': ';'.join(constant_within),
        'in_model': 'yes' if column in measurer.row.covariates else 'no',
    } | measure_shape(values, kind)


def measure_shape(values: pd.Series, kind: str) -> dict:
    """The missing share, then the statistics the column's kind defines over its present values,
    a count's the continuous ones."""
    kind = 'continuous' if kind == 'count' else kind
    shape = {'missing_share': round(float(values.isna().mean()), 4)}
    observed = values.dropna()
    if observed.empty:
        return shape
    shape['unique_share'] = round(observed.nunique() / len(observed), 4)
    if kind == 'continuous':
        shape |= measure_moments(observed)
    if kind in ('continuous', 'ordered'):
        shape |= measure_bounds(observed)
    if kind != 'continuous':
        counts = observed.value_counts()
        present = counts[counts > 0]  # a categorical may carry unused levels
        shape['rare_level_share'] = round(float(present.min() / present.sum()), 4)
    return shape


def measure_moments(values: pd.Series) -> dict:
    """Fisher's G1 and G2 and the share beyond four sample standard deviations.
    None for a constant column."""
    if values.nunique() < 2:
        return {}
    z = (values - values.mean()) / values.std()
    return {
        'skewness': round(float(values.skew()), 4),  # blank under three values
        'excess_kurtosis': round(float(values.kurt()), 4),  # blank under four
        'outlier_share': round(float((z.abs() > 4).mean()), 4),
    }


def measure_bounds(values: pd.Series) -> dict:
    """The shares at the minimum, the maximum and zero; zero only for numeric values or levels."""
    bounds = {
        'min_share': round(float((values == values.min()).mean()), 4),
        'max_share': round(float((values == values.max()).mean()), 4),
    }
    # a declared ordered scale holds numbers, a loaded one levels
    loaded = values.cat.categories if isinstance(values.dtype, pd.CategoricalDtype) else values
    if pd.api.types.is_numeric_dtype(loaded):
        bounds['zero_share'] = round(float((values == 0).mean()), 4)
    return bounds
