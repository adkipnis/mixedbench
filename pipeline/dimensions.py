"""dimensions.py measures dimensions.csv: a row per grouping factor of a registry row.

pipeline:
---------
a measurer
-> the grouping factors' relation              classify_relation
-> the documented and the full design's width  count_design_columns
-> both designs' condition indexes             measure_condition_indexes
-> each grouping factor's group sizes          measure_group_sizes
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd
from mixedbench.contract import Problem, Refused, classify_relation, count_width
from mixedbench.registry.row import Row, parts
from pipeline.schema import IDENTITY

if TYPE_CHECKING:  # only a type: measure.py imports this module
    from pipeline.measure import Measurer

# =====================================================================================
# globals
# =====================================================================================
CONDITIONS = ('condition_doc', 'condition_all')
DIMENSION_COLUMNS = (
    *IDENTITY, 'factor', 'n_factors', 'relation', 'd_doc', 'd_all', *CONDITIONS, 'n_obs',
    'n_groups', 'group_size_min', 'group_size_p10', 'group_size_p50', 'group_size_p90',
    'group_size_max', 'singleton_share', 'cv', 'alpha',
)  # fmt: skip


def fit_alpha(sizes: pd.Series) -> float:
    """The concentration of a symmetric Dirichlet matched to the group-size proportions by
    their variance, Var(p) = (1 − 1/m) / (m (m α + 1)) solved for α. Balanced sizes give inf."""
    m = len(sizes)
    p = sizes / sizes.sum()
    variance = float(((p - 1 / m) ** 2).mean())
    if variance == 0:
        return float('inf')
    return ((1 - 1 / m) / (m * variance) - 1) / m


def pick_observed(values: pd.Series, q: float) -> int | float:
    """The observed value at or below the level under p50, at or above from p50 on."""
    v = values.quantile(q, interpolation='higher' if q >= 0.5 else 'lower')
    return int(v) if float(v).is_integer() else float(v)


# =====================================================================================
# dimensions.csv: relation -> design columns -> condition indexes -> group sizes
# =====================================================================================
def measure(measurer: Measurer) -> list[dict]:
    relation = classify_relation(measurer.table, measurer.grouping_factors)
    shared = {'n_factors': len(measurer.grouping_factors), 'relation': relation}
    shared |= count_design_columns(measurer) | measure_condition_indexes(measurer)
    dimensions = []
    for grouping_factor in measurer.grouping_factors:
        sizes = measure_group_sizes(measurer, grouping_factor)
        dimensions.append(measurer.identity | {'factor': grouping_factor} | shared | sizes)
    return dimensions


def count_design_columns(measurer: Measurer) -> dict:
    """d_doc counts the documented model's columns, d_all every covariate column plus the
    documented interactions. Continuous and binary count 1, categorical k − 1, an interaction
    the product."""
    width = {c: count_width(*measurer.column_types[c]) for c in measurer.column_names}
    interactions = measurer.row.interactions
    d_interactions = sum(np.prod([width[c] for c in parts(term)]) for term in interactions)
    d_doc = sum(width[c] for c in measurer.row.covariates) + d_interactions
    d_all = sum(width.values()) + d_interactions
    return {'d_doc': int(d_doc), 'd_all': int(d_all)}


def measure_condition_indexes(measurer: Measurer) -> dict:
    """The condition index of the documented design and of the design over every column, both
    built by the contract. Blank where the contract refuses the row."""
    try:
        conditions = {'condition_doc': _measure_condition(measurer.row, measurer.table)}
    except Refused:
        return {}
    # the documented covariates first, so the drop keeps the parts of their interactions
    others = [c for c in measurer.column_names if c not in measurer.row.covariates]
    covariates = (*measurer.row.covariates, *others)
    everything = dataclasses.replace(measurer.row, covariates=covariates)
    try:
        return conditions | {'condition_all': _measure_condition(everything, measurer.table)}
    except Refused:  # no complete row
        return conditions


def _measure_condition(row: Row, table: pd.DataFrame) -> float:
    """The condition index of the row's design, inf without building it when its coded columns
    before the contract's drop outnumber its rows, as the flat pass measures a design too wide
    to drop."""
    columns, rows = Problem.count_columns(row, table)
    if columns > rows:
        return float('inf')
    problem = Problem.build(row, table)
    return compute_condition_index(problem.standardized()[list(problem.design)])


def compute_condition_index(design: pd.DataFrame) -> float:
    """σ_max / σ_min of a standardized design with each column scaled to unit length
    (Belsley, Kuh and Welsch 1980), inf when rank-deficient."""
    n, d = design.shape
    # more columns than rows are dependent, and so wide a design is costly to scale and takes
    # hours to decompose
    if d > n:
        return float('inf')
    scaled = (design / np.sqrt((design**2).sum())).to_numpy()
    singular = np.linalg.svd(scaled, compute_uv=False)  # (d,), descending
    # numpy's matrix_rank rule on the same singular values, so a wide design is decomposed once
    tolerance = singular[0] * (max(n, d) * np.finfo(singular.dtype).eps)
    if singular[-1] <= tolerance:
        return float('inf')
    return round(float(singular[0] / singular[-1]), 4)


def measure_group_sizes(measurer: Measurer, grouping_factor: str) -> dict:
    sizes = measurer.table[grouping_factor].value_counts()
    sizes = sizes[sizes > 0]  # a categorical may carry unused levels
    return {
        'n_obs': int(sizes.sum()),
        'n_groups': len(sizes),
        'group_size_min': int(sizes.min()),
        'group_size_p10': pick_observed(sizes, 0.1),
        'group_size_p50': pick_observed(sizes, 0.5),
        'group_size_p90': pick_observed(sizes, 0.9),
        'group_size_max': int(sizes.max()),
        'singleton_share': round(float((sizes == 1).mean()), 4),
        'cv': round(float(np.std(sizes) / np.mean(sizes)), 4),
        'alpha': round(fit_alpha(sizes), 4),
    }
