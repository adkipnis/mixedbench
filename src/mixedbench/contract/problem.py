"""problem.py defines the contract: a registry row and its table go in, a `Problem` comes out.

A problem holds the table a model is fitted to and metadata:
the model formula, model family, prior, train/test splits, scales, and parameter names.
`Problem.build` follows six decisions.
1. Reproducible: a problem depends only on the pins, the row and the contract version.
   The splits are seeded by the problem id.
2. Uniform: the response type fixes the family.
   One prior serves every problem.
   One typing rule decides each column's kind.
3. Complete cases only: a row that misses a model value is dropped.
   A design column the columns before it span over the kept rows is dropped and recorded.
   A dropped part stays in the table while a kept interaction needs it, as lme4 keeps `a:b`.
   A row outside the contract (a categorical response, a censored model,
   doses on rows without a response) raises `Refused`.
4. Five levels per grouping factor: a factor with fewer over the kept rows
   becomes a categorical covariate, since so few groups barely inform a standard deviation.
   A row left without a factor, or with random slopes on such a factor, raises `Refused`.
5. Scaled per fold: the table stays in raw units.
   Each fold records the scales of the rows every fit of the fold sees.
   The table holds no interaction, since a fitter builds it from its standardized parts.
6. Parameter names are based on brms and are in brms's block order.

pipeline:
---------
a typed registry row and its loaded table
-> refused if outside the contract             _refuse_uncovered, _refuse_separated
-> composites added, incomplete rows dropped   with_composites, _drop_incomplete
-> few-level factors made covariates           _convert_few_level_factors
-> each covariate's kind and coded columns     _type_covariates, _code_terms
-> the columns the earlier ones span dropped   drop_aliased
-> the design and the parts the table holds    _assemble_design, _select_parts
-> the factors and response                    _code_factor, _code_response
-> the regimes' folds, test rows and ranks     _deal_regimes
-> each fold's scales                          _measure_folds
-> the family, prior and parameter names       _assign_prior, _name_parameters
-> the problem                                 build
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Iterable
from dataclasses import dataclass, replace
from importlib.metadata import version
from itertools import combinations
from typing import Literal, get_args

import numpy as np
import pandas as pd

from mixedbench.registry.row import Row, parts

# =====================================================================================
# the problem's records
# =====================================================================================
# the constants, aliases and records the problem and its builder share
CONTRACT = int(version('mixedbench').partition('.')[0])  # the package's major version
Regime = Literal['full', 'rows', 'groups', 'reveal']
DEALT = get_args(Regime)[1:]  # the regimes dealt into folds, a table column each
REVEAL_LEVELS = (1, 2, 4, 8, 16, 32, 64, 128, 256, 512)  # a held group's own rows a fit sees
REPLICATIONS = 5  # seeded orders of a held group's own rows
RANKS = tuple(f'rank_{replication}' for replication in range(REPLICATIONS))
# the table's columns that deal the regimes
REGIME_COLUMNS = (*DEALT, 'test', *RANKS)
Grouping = Literal['single', 'nested', 'crossed', 'mixed']  # how a problem's factors relate
# a column's kind, by the typing rule
Kind = Literal['continuous', 'binary', 'categorical', 'ordered']
# the family rule: the response type sets brms's family and link
FAMILY = {
    'continuous': ('gaussian', 'identity'),
    'binary': ('bernoulli', 'logit'),
    'count': ('poisson', 'log'),
    'binomial': ('binomial', 'logit'),
    'ordinal': ('cumulative', 'logit'),
}
Coded = dict[str, dict[str, pd.Series]]  # the coded columns of each covariate or interaction
TOLERANCE = 1e-7  # R's qr default, which lme4's rank check passes on


@dataclass(frozen=True)
class Prior:
    distribution: str  # brms's name: normal, student_t (a half-t on sd and sigma), lkj
    parameters: tuple[float, ...]


@dataclass(frozen=True)
class Scale:
    mean: float
    sd: float  # the sample standard deviation, as R's `scale` computes it


@dataclass(frozen=True)
class Dimensions:
    """A problem's sizes over its kept rows and the factors the five-level rule leaves.
    A per-factor size is a tuple in `factors` order."""

    n: int  # rows
    d: int  # design columns, `Intercept` included
    grouping: Grouping
    m: tuple[int, ...]  # groups
    q: tuple[int, ...]  # random effects per group: the intercept and the slopes' coded columns
    n_i_min: tuple[int, ...]  # rows of the smallest group
    n_i_max: tuple[int, ...]  # rows of the largest group


class Refused(Exception):
    """The contract does not cover the row. `reason` says why."""

    def __init__(self, id: str, reason: str) -> None:
        super().__init__(f'{id}: {reason}')
        self.reason = reason


# =====================================================================================
# the rules shared with the pipeline
# =====================================================================================
# the pipeline uses these rules too, so its design widths, coded columns and factor
# relations match the builds
def column_kind(values: pd.Series) -> tuple[Kind, int | str]:
    """Returns a column's kind and optionally its level count k."""
    distinct = values.dropna().nunique()
    dtype = values.dtype
    categorical = isinstance(dtype, pd.CategoricalDtype)
    if categorical and dtype.ordered:
        return 'ordered', distinct
    if distinct == 2:
        return 'binary', 2
    if categorical or pd.api.types.is_string_dtype(dtype):
        return 'categorical', distinct
    return 'continuous', ''


def count_width(kind: Kind, levels: int | str) -> int:
    """Returns the design columns `code_covariate` codes a covariate of the kind into."""
    if kind in ('categorical', 'ordered'):
        return levels - 1
    return 1


def order_levels(values: pd.Series) -> tuple:
    """Returns the loaded level order.
    A plain column orders as the loader orders a declared one."""
    if not isinstance(values.dtype, pd.CategoricalDtype):
        values = values.astype('category')
    return tuple(values.cat.remove_unused_categories().cat.categories)


def code_covariate(values: pd.Series) -> dict[str, pd.Series]:
    """Returns a covariate's design columns:
    - A continuous covariate stays raw.
    - A binary one becomes 0/1.
    - Any other becomes treatment contrasts `<column>[<level>]`.
    The first loaded level is used as the reference."""
    kind, _ = column_kind(values)
    return _code_by_kind(values, kind)


def _code_by_kind(values: pd.Series, kind: Kind) -> dict[str, pd.Series]:
    column = values.name
    if kind == 'continuous':
        return {column: values.astype(float)}
    loaded = order_levels(values)
    if kind == 'binary':
        return {column: (values != loaded[0]).astype(float)}
    contrasts = {}
    for level in loaded[1:]:
        contrasts[f'{column}[{level}]'] = (values == level).astype(float)
    return contrasts


def drop_aliased(coded: Coded, rows: int) -> tuple[Coded, tuple[str, ...]]:
    """Drops each coded column that `Intercept` and the columns kept before it span over the
    rows, and lists it, as lme4 drops the columns of a rank-deficient model matrix."""
    # R's qr, as lme4 calls it, moves a column to the end when the norm it keeps beyond the
    # columns before it falls under the tolerance times its own (LINPACK's dqrdc2).
    # The kept columns' orthonormal basis grows by Gram-Schmidt, run twice per column
    # (Giraud, Langou and Rozložník 2005), so a column costs one pass over the basis.
    width = 1 + sum(len(columns) for columns in coded.values())  # with `Intercept`
    basis = np.empty((rows, min(rows, width)), order='F')  # (n, d) at most
    basis[:, 0] = 1 / math.sqrt(rows)  # `Intercept`
    k = 1  # the columns kept so far
    kept = {}
    dropped = []
    for term, columns in coded.items():
        kept[term] = {}
        for name, column in columns.items():
            values = column.to_numpy(dtype=float)
            residual = values
            for _ in range(2):
                spanned = basis[:, :k]
                weights = spanned.T @ residual  # (k,)
                residual = residual - spanned @ weights
            norm = np.linalg.norm(residual)
            if norm <= TOLERANCE * np.linalg.norm(values):
                dropped.append(name)
            else:
                kept[term][name] = column
                basis[:, k] = residual / norm
                k += 1
    return kept, tuple(dropped)


def find_holders(table: pd.DataFrame, a: str, b: str) -> list[str]:
    """The factors whose groups hold whole groups of the other: none when the two cross,
    both when they partition the rows alike."""
    levels = table[[a, b]].drop_duplicates()
    holders = []
    if _has_one_parent(levels, b, a):
        holders.append(a)
    if _has_one_parent(levels, a, b):
        holders.append(b)
    return holders


def _has_one_parent(levels: pd.DataFrame, child: str, parent: str) -> bool:
    parents = levels.groupby(child, observed=True)[parent].nunique()
    return bool(parents.max() == 1)


def classify_relation(table: pd.DataFrame, factors: tuple[str, ...]) -> Grouping:
    """A pair is nested when every group of one factor lies in one group of the other."""
    if len(factors) == 1:
        return 'single'
    nested = {bool(find_holders(table, a, b)) for a, b in combinations(factors, 2)}
    if nested == {True}:
        return 'nested'
    if nested == {False}:
        return 'crossed'
    return 'mixed'


def with_composites(table: pd.DataFrame, factors: tuple[str, ...]) -> pd.DataFrame:
    """Adds each composite factor `a:b` as a column that joins its parts' levels."""
    composites = {}
    for factor in factors:
        columns = parts(factor)
        if len(columns) > 1:
            composite = table[columns[0]].astype(str)
            for part in columns[1:]:
                composite = composite + ':' + table[part].astype(str)  # missing stays missing
            composites[factor] = composite
    return table.assign(**composites)


# =====================================================================================
# the problem
# =====================================================================================
@dataclass(frozen=True)
class Problem:
    id: str  # <source>/<object>/<model_index>
    table: pd.DataFrame  # the covariates' coded columns in raw units, one row per kept row
    # the column roles in `table`: the factors hold 0-based codes.
    # `rows`, `groups` and `reveal` hold the fold each row is held out in, -1 for none.
    # `test` marks the test rows.
    # `rank_<r>` holds an own row's rank in replication r, -1 for none.
    design: tuple[str, ...]  # `Intercept` first, the interactions last
    response: str
    factors: tuple[str, ...]
    levels: dict[str, tuple]  # each recoded column's levels, in code order
    # per regime and fold, the mean and SD of each continuous column over the rows every fit of
    # the fold sees, with `full` as one fold that holds nothing out
    scales: dict[Regime, tuple[dict[str, Scale], ...]]
    dropped_share: float  # the share of loaded rows dropped for a missing model value
    # the coded columns the columns before them span; `table` keeps those a kept interaction needs
    dropped_columns: tuple[str, ...]
    trials: str | None  # the trials column of a binomial response
    family: str  # brms's name, set by the family rule
    link: str
    prior: dict[str, Prior]  # one prior per brms class the problem has
    parameters: tuple[str, ...]  # the names of the global parameters, in order
    correlations: dict[str, tuple[str, ...]]  # the elements of each `cor[<factor>]`, in order
    contract: int  # the version of the contract the problem was built under

    @classmethod
    def build(cls, row: Row, table: pd.DataFrame) -> Problem:
        """Raises `Refused` if the contract does not cover the row."""
        return _Builder(row, table).build()

    @classmethod
    def count_columns(cls, row: Row, table: pd.DataFrame) -> tuple[int, int]:
        """Returns the coded columns `build` would pass to the drop, `Intercept` included, and the
        complete rows, without coding them. Raises `Refused` as `build` does."""
        return _Builder(row, table).count_columns()

    def standardized(
        self, regime: Regime = 'full', fold: int = 0, level: int = 0, replication: int = 0
    ) -> pd.DataFrame:
        """Returns the standardized model columns of the rows a fit on the regime's `fold` sees,
        with a dropped part a kept interaction needs, and the table's index.
        Under `reveal`, a fit at `level` in `replication` sees the batch's pool and the own rows
        of its groups ranked below `level`, so level 0 sees the pool alone.
        Continuous columns are z-scored with the fold's scales.
        An interaction is the product of its standardized parts,
        see Aiken & West (1991) and Gelman (2008)."""
        self._check_selection(regime, fold, level, replication)
        seen = _mark_seen_rows(self.table, regime, fold, level, replication)
        return self._standardize(seen, self.scales[regime][fold])

    def held(self, regime: Regime, fold: int) -> pd.DataFrame:
        """Returns the standardized model columns of the rows the regime's `fold` holds out,
        under the fold's scales and with the table's index. `full` holds none."""
        self._check_selection(regime, fold)
        held = _mark_held_rows(self.table, regime, fold)
        return self._standardize(held, self.scales[regime][fold])

    def revealed(self, batch: int) -> pd.DataFrame:
        """Returns every row of the table, standardized under the reveal `batch`'s scales, with
        the columns that select a fit's rows: `held` for the batch's own groups, `test`, and the
        ranks. A fit at `level` in `replication` sees the rows without `held` and the held rows
        ranked below `level`, as `standardized` selects them; all of a batch's fits share one
        table, so a fitter reads it once."""
        self._check_selection('reveal', batch)
        every = pd.Series(True, index=self.table.index)
        table = self._standardize(every, self.scales['reveal'][batch])
        table['held'] = _mark_held_rows(self.table, 'reveal', batch)
        table['test'] = self.table['test'] & table['held']
        for rank in RANKS:
            table[rank] = self.table[rank].where(table['held'], -1)
        return table

    def reveal_levels(self, batch: int, top: int | None = None) -> tuple[int, ...]:
        """Returns 0 and the reveal levels a fit of `batch` needs: up to the first that shows
        every own row of its largest group, as the levels above it add no row.
        `top` caps the levels at a smaller one."""
        self._check_selection('reveal', batch)
        own = (self.table['reveal'] == batch) & ~self.table['test']
        largest = int(self.table.loc[own, self.factors[0]].value_counts().max())
        levels = [0]
        for level in REVEAL_LEVELS:
            if top is not None and level > top:
                break
            levels.append(level)
            if level >= largest:
                break
        return tuple(levels)

    @property
    def reveal_batches(self) -> int:
        """Returns the number of reveal batches."""
        return len(self.scales['reveal'])

    def _check_selection(
        self, regime: Regime, fold: int, level: int = 0, replication: int = 0
    ) -> None:
        """Refuses a fold the regime lacks, and a level or replication the reveal does not deal
        or either under another regime."""
        folds = len(self.scales[regime])
        if fold not in range(folds):
            raise ValueError(f'fold {fold} is not one of 0 to {folds - 1} under {regime}')
        if regime == 'reveal':
            if level not in (0, *REVEAL_LEVELS):
                levels = ', '.join(map(str, REVEAL_LEVELS))
                raise ValueError(f'level {level} is not one of 0, {levels}')
            if replication not in range(REPLICATIONS):
                raise ValueError(f'replication {replication} is not one of 0 to {REPLICATIONS - 1}')
        elif level or replication:
            reason = f'a level or replication selects rows only in the reveal, not in {regime}'
            raise ValueError(reason)

    def _standardize(self, marked: pd.Series, scales: dict[str, Scale]) -> pd.DataFrame:
        """Returns the model columns of the marked rows, standardized by `scales`."""
        coded = self.list_coded()
        others = [self.response]
        if self.trials:
            others.append(self.trials)
        others += self.factors
        table = self.table.loc[marked, [*coded, *others]]
        for column, scale in scales.items():
            table[column] = (table[column] - scale.mean) / scale.sd
        products = {}
        for column, operands in self.find_interactions().items():
            products[column] = table[list(operands)].prod(axis=1)
        return table.assign(**products)[[*coded, *products, *others]]

    def list_coded(self) -> list[str]:
        """Returns the table's coded columns, `Intercept` first: the design's but its interactions,
        and a dropped part a kept interaction needs."""
        others = {self.response, self.trials, *self.factors, *REGIME_COLUMNS}
        return [column for column in self.table.columns if column not in others]

    def find_interactions(self) -> dict[str, tuple[str, ...]]:
        """Returns each interaction of the design with its parts, in order."""
        return _find_interactions(self.design, self.list_coded())

    def global_draws(self) -> tuple[str, ...]:
        """Returns `parameters` with each `cor[<factor>]` split into its pairs.
        A pair is `cor[<factor>][<a>,<b>]`, in brms's order."""
        blocks = {}
        for factor, elements in self.correlations.items():
            blocks[f'cor[{factor}]'] = elements
        names = []
        for name in self.parameters:
            if name in blocks:
                pairs = combinations(blocks[name], 2)
                names += [f'{name}[{a},{b}]' for a, b in pairs]
            else:
                names.append(name)
        return tuple(names)

    def local_draws(self) -> dict[str, tuple[str, ...]]:
        """Returns the names of each factor's random effects.
        The intercept's are `r[<factor>][<j>]`, a slope's are `r[<x>|<factor>][<j>]`.
        `<j>` is a group's code in the table."""
        local = {}
        for factor in self.factors:
            slopes = [f'{slope}|{factor}' for slope in self.slopes(factor)]
            effects = [factor, *slopes]  # the intercept first
            groups = range(len(self.levels[factor]))
            names = []
            for effect in effects:
                names += [f'r[{effect}][{j}]' for j in groups]
            local[factor] = tuple(names)
        return local

    def slopes(self, factor: str) -> tuple[str, ...]:
        """Returns the coded columns with a random slope on `factor`, in `sd` order."""
        suffix = f'|{factor}]'
        slopes = []
        for name in self.parameters:
            if name.startswith('sd[') and name.endswith(suffix):
                slope = name.removeprefix('sd[').removesuffix(suffix)
                slopes.append(slope)
        return tuple(slopes)

    def measure_dimensions(self) -> Dimensions:
        sizes = [self.table[factor].value_counts() for factor in self.factors]
        return Dimensions(
            n=len(self.table),
            d=len(self.design),
            grouping=classify_relation(self.table, self.factors),
            m=tuple(len(groups) for groups in sizes),
            q=tuple(1 + len(self.slopes(factor)) for factor in self.factors),
            n_i_min=tuple(int(groups.min()) for groups in sizes),
            n_i_max=tuple(int(groups.max()) for groups in sizes),
        )


def _mark_seen_rows(
    table: pd.DataFrame, regime: Regime, fold: int, level: int = 0, replication: int = 0
) -> pd.Series:
    """Returns whether a fit on the regime's `fold` sees each row, at `level` in `replication`
    under `reveal`."""
    seen = ~_mark_held_rows(table, regime, fold)
    if regime == 'reveal':
        ranks = table[RANKS[replication]]  # -1 off the held groups' own rows
        seen |= (ranks >= 0) & (ranks < level)
    return seen


def _mark_held_rows(table: pd.DataFrame, regime: Regime, fold: int) -> pd.Series:
    """Returns whether the regime's `fold` holds each row out. `full` holds none."""
    if regime == 'full':
        return pd.Series(False, index=table.index)
    return table[regime] == fold


def _find_interactions(design: Iterable[str], coded: list[str]) -> dict[str, tuple[str, ...]]:
    """Returns each design column that is not a coded one, an interaction, with its parts."""
    covariates = set(coded)
    interactions = {}
    for column in design:
        if column not in covariates:
            interactions[column] = _split_interaction(column, coded)
    return interactions


def _split_interaction(column: str, coded: list[str]) -> tuple[str, ...]:
    """Returns the coded parts of an interaction column, read left to right."""
    # a level may contain `:`, so each part is the longest coded column that matches
    parts = []
    rest = column
    while rest:
        matches = [c for c in coded if rest == c or rest.startswith(f'{c}:')]
        part = max(matches, key=len)
        parts.append(part)
        rest = rest[len(part) + 1 :]  # past the part and its `:`
    return tuple(parts)


# =====================================================================================
# the builder
# =====================================================================================
# the steps behind `Problem.build`, one per rule of the contract
class _Builder:
    CENSORED = ('cox', 'weibull')
    # the prior on the standardized scale, one per brms class
    PRIOR = {
        'Intercept': Prior('normal', (0, 2.5)),
        'b': Prior('normal', (0, 2.5)),
        'sd': Prior('student_t', (3, 0, 2.5)),
        'cor': Prior('lkj', (1,)),
        'sigma': Prior('student_t', (3, 0, 2.5)),
    }
    FOLDS = 5  # per split regime; at most FEWEST_LEVELS, so no `groups` fold is empty
    FEWEST_LEVELS = 5  # of a grouping factor; one with fewer becomes a categorical covariate
    REVEALED = 100  # the most groups the reveal holds out
    BATCH = 5  # the most groups a reveal batch holds out together
    TEST_SHARE = 0.2  # of a group's rows that no level of the reveal shows

    def __init__(self, row: Row, table: pd.DataFrame) -> None:
        self.row = row
        self.id = row.id
        self._refuse_uncovered()
        self._refuse_separated(table)
        composed = with_composites(table, row.grouping_factors)
        self.table = self._drop_incomplete(composed)
        if self.table.empty:
            raise Refused(self.id, 'no row has every model value')
        self.dropped_share = (len(table) - len(self.table)) / len(table)
        self._convert_few_level_factors()

    def build(self) -> Problem:
        kinds = self._type_covariates()
        terms = self._code_terms(kinds)
        coded, dropped_columns = drop_aliased(terms, len(self.table))
        design = self._assemble_design(coded)
        covariates = self._select_parts(terms, design)
        factors = {factor: self._code_factor(factor) for factor in self.row.grouping_factors}
        regimes = self._deal_regimes(factors)
        columns = covariates | self._code_response() | factors | regimes
        table = pd.DataFrame(columns).reset_index(drop=True)
        correlations = self._list_correlations(coded)
        levels = self._list_levels(kinds)
        family, link = FAMILY[self.row.response_type]
        return Problem(
            id=self.id,
            table=table,
            design=tuple(design),
            response=self.row.response,
            factors=self.row.grouping_factors,
            levels=levels,
            scales=self._measure_folds(table, kinds),
            dropped_share=self.dropped_share,
            dropped_columns=dropped_columns,
            trials=self.row.trials or None,
            family=family,
            link=link,
            prior=self._assign_prior(design, correlations),
            parameters=self._name_parameters(design, coded, correlations, levels),
            correlations=correlations,
            contract=CONTRACT,
        )

    def count_columns(self) -> tuple[int, int]:
        # each covariate codes into the columns `code_covariate` gives its kind, an interaction
        # into the product of its parts'
        widths = {}
        for column in self.row.covariates:
            widths[column] = count_width(*column_kind(self.table[column]))
        columns = 1 + sum(widths.values())  # with `Intercept`
        for term in self.row.interactions:
            columns += math.prod(widths[part] for part in parts(term))
        return columns, len(self.table)

    # -------------------------------------------------------------------------------------
    # rows -> coding -> splits -> scales -> model
    # -------------------------------------------------------------------------------------

    def _refuse_uncovered(self) -> None:
        """Refuses a categorical response and a censored model."""
        if self.row.response_type == 'categorical':
            raise Refused(self.id, 'a categorical response is outside suite 1.1 (ADR 0001)')
        if self.row.family in self.CENSORED:
            reason = f'family {self.row.family} is a censored model, outside suite 1.1 (ADR 0001)'
            raise Refused(self.id, reason)

    def _refuse_separated(self, table: pd.DataFrame) -> None:
        """Refuses a covariate that varies only over rows without a response,
        as doses on dosing rows apart from the concentrations."""
        responded = table[table[self.row.response].notna()]
        for column in self.row.covariates:
            if responded[column].nunique() == 1 and table[column].nunique() > 1:
                raise Refused(self.id, f'{column} varies only over rows without a response')

    def _drop_incomplete(self, table: pd.DataFrame) -> pd.DataFrame:
        """Drops the rows that miss a model value."""
        model = [self.row.response, *self.row.covariates]
        for factor in self.row.grouping_factors:
            model += parts(factor)  # a composite is missing where a part is
        if self.row.trials:
            model.append(self.row.trials)
        return table.dropna(subset=model)

    def _convert_few_level_factors(self) -> None:
        """Turns each grouping factor of fewer than FEWEST_LEVELS levels over the kept rows into a
        categorical covariate, after the row's own.
        Refuses a row with random slopes on such a factor or with no other factor."""
        few = []
        kept = []
        for factor in self.row.grouping_factors:
            if self.table[factor].nunique() < self.FEWEST_LEVELS:
                few.append(factor)
            else:
                kept.append(factor)
        levels = f'fewer than {self.FEWEST_LEVELS} levels'
        for term in self.row.random_slopes:
            if term.factor in few:
                raise Refused(self.id, f'random slopes on {term.factor}, which has {levels}')
        if not kept:
            raise Refused(self.id, f'every grouping factor has {levels}')
        covariates = (*self.row.covariates, *few)
        self.row = replace(self.row, grouping_factors=tuple(kept), covariates=covariates)
        # integer codes would type as continuous
        self.table = self.table.astype({factor: 'category' for factor in few})

    def _type_covariates(self) -> dict[str, Kind]:
        """Returns each covariate's kind, by the typing rule."""
        kinds = {}
        for column in self.row.covariates:
            kinds[column], _ = column_kind(self.table[column])
        return kinds

    def _code_terms(self, kinds: dict[str, Kind]) -> Coded:
        """Returns the coded columns of each covariate, then of each interaction."""
        coded = {}
        for covariate in self.row.covariates:
            coded[covariate] = _code_by_kind(self.table[covariate], kinds[covariate])
        for term in self.row.interactions:
            coded[term] = self._code_interaction(term, coded)
        return coded

    @staticmethod
    def _code_interaction(term: str, coded: Coded) -> dict[str, pd.Series]:
        """Returns the products of the parts' coded columns, named `<a>:<b>`."""
        first, *rest = parts(term)
        columns = coded[first]
        for part in rest:
            products = {}
            for name, column in columns.items():
                for part_name, part_column in coded[part].items():
                    products[f'{name}:{part_name}'] = column * part_column
            columns = products
        return columns

    def _assemble_design(self, coded: Coded) -> dict[str, pd.Series]:
        """Returns `Intercept`, then the coded columns in the row's order."""
        design = {'Intercept': pd.Series(1.0, index=self.table.index)}
        for columns in coded.values():
            design.update(columns)
        return design

    def _select_parts(self, terms: Coded, design: dict[str, pd.Series]) -> dict[str, pd.Series]:
        """Returns `Intercept` and the covariates' coded columns that the design keeps or a kept
        interaction needs, which a fitter builds from them."""
        covariates = {'Intercept': design['Intercept']}
        for covariate in self.row.covariates:
            covariates.update(terms[covariate])
        # a dropped part stays while a kept interaction needs it, as lme4 drops `a` and keeps `a:b`
        needed = set(design)
        for operands in _find_interactions(design, list(covariates)).values():
            needed.update(operands)
        return {name: column for name, column in covariates.items() if name in needed}

    def _code_factor(self, column: str) -> pd.Series:
        """Returns the column's 0-based codes, in the loaded level order."""
        values = self.table[column]
        levels = order_levels(values)
        codes = pd.Categorical(values, categories=levels).codes
        return pd.Series(codes, index=self.table.index)

    def _code_response(self) -> dict[str, pd.Series]:
        """Codes the response by its type. A binomial response comes with its trials."""
        values = self.table[self.row.response]  # continuous, count and binomial: as loaded
        if self.row.response_type == 'binary':  # 0/1, with the first loaded level as 0
            first = order_levels(values)[0]
            values = (values != first).astype(int)
        if self.row.response_type == 'ordinal':  # 1-based, in the loaded level order
            values = self._code_factor(self.row.response) + 1
        response = {self.row.response: values}
        if self.row.trials:
            response[self.row.trials] = self.table[self.row.trials]
        return response

    def _list_levels(self, kinds: dict[str, Kind]) -> dict[str, tuple]:
        """Returns the loaded level order of each recoded column."""
        recoded = [column for column, kind in kinds.items() if kind != 'continuous']
        if self.row.response_type in ('binary', 'ordinal'):
            recoded.append(self.row.response)
        recoded += self.row.grouping_factors
        return {column: order_levels(self.table[column]) for column in recoded}

    def _deal_regimes(self, factors: dict[str, pd.Series]) -> dict[str, pd.Series]:
        """Deals the regimes into folds, seeded by the problem id."""
        digest = hashlib.sha256(self.id.encode()).digest()
        seed = int.from_bytes(digest[:8], 'big')
        rng = np.random.default_rng(seed)
        first = factors[self.row.grouping_factors[0]]
        rows = self._deal_rows(rng, factors)  # drawn before the groups
        groups = self._deal_groups(rng, first)
        reveal = self._deal_reveal(rng, first.to_numpy())  # drawn last, so `rows` and `groups` stay
        return {'rows': rows, 'groups': groups, **reveal}

    def _deal_rows(self, rng: np.random.Generator, factors: dict[str, pd.Series]) -> pd.Series:
        """Returns each row's fold, the rows dealt into FOLDS folds in seeded order.
        The first row of every group of every factor stays in no fold, as -1."""
        n = len(self.table)
        order = self._draw_order(rng, n)  # (n,) row positions
        spare = np.ones(n, dtype=bool)  # (n,) in seeded order
        for codes in factors.values():
            ordered = pd.Series(codes.to_numpy()[order])  # (n,) in seeded order
            spare &= ordered.duplicated().to_numpy()  # not the group's first row
        dealt = order[spare]  # the spare rows' positions, in seeded order
        row_folds = np.full(n, -1, dtype=np.int8)  # (n,)
        row_folds[dealt] = np.arange(len(dealt)) % self.FOLDS
        return pd.Series(row_folds, index=self.table.index)

    def _deal_groups(self, rng: np.random.Generator, codes: pd.Series) -> pd.Series:
        """Returns each row's fold.
        Its group is dealt whole into FOLDS folds in seeded order."""
        groups = codes.max() + 1
        order = self._draw_order(rng, groups)  # (m,) group codes
        group_folds = np.empty(groups, dtype=np.int8)  # (m,)
        group_folds[order] = np.arange(groups) % self.FOLDS
        return pd.Series(group_folds[codes.to_numpy()], index=self.table.index)  # (n,)

    def _deal_reveal(self, rng: np.random.Generator, codes: np.ndarray) -> dict[str, pd.Series]:
        """Returns each row's batch, whether it is a test row and its rank in each replication."""
        index = self.table.index
        batches = self._deal_batches(rng, codes)
        test = self._mark_test_rows(rng, codes)
        own = (batches >= 0) & ~test  # (n,) the held groups' own rows
        columns = {'reveal': pd.Series(batches, index=index), 'test': pd.Series(test, index=index)}
        for rank in RANKS:
            order = self._draw_order(rng, len(codes))  # (n,) row positions
            listed = order[own[order]]  # the own rows' positions, in seeded order
            ranks = self._rank_in_groups(listed, codes)  # (n,)
            columns[rank] = pd.Series(ranks, index=index)
        return columns

    def _deal_batches(self, rng: np.random.Generator, codes: np.ndarray) -> np.ndarray:
        """Returns each row's batch.
        The first REVEALED groups of a seeded order are dealt whole into batches of BATCH groups.
        A group outside them is -1."""
        groups = codes.max() + 1
        order = self._draw_order(rng, groups)  # (m,) group codes
        held = min(self.REVEALED, groups)
        size = min(self.BATCH, groups // self.FOLDS)  # at most a `groups` fold
        group_batches = np.full(groups, -1, dtype=np.int8)  # (m,)
        group_batches[order[:held]] = np.arange(held) // size
        return group_batches[codes]  # (n,)

    def _mark_test_rows(self, rng: np.random.Generator, codes: np.ndarray) -> np.ndarray:
        """Returns whether each row is a test row: one of the first TEST_SHARE of its group's rows
        in a seeded order, rounded and at least one."""
        order = self._draw_order(rng, len(codes))  # (n,) row positions
        ranks = self._rank_in_groups(order, codes)  # (n,)
        sizes = np.bincount(codes)  # (m,)
        tests = np.maximum(1, np.round(self.TEST_SHARE * sizes))  # (m,)
        return ranks < tests[codes]  # (n,)

    @staticmethod
    def _rank_in_groups(order: np.ndarray, codes: np.ndarray) -> np.ndarray:
        """Returns each row's rank within its group in `order`, -1 for a row `order` leaves out."""
        ranks = np.full(len(codes), -1, dtype=np.int32)  # (n,)
        listed = codes[order]  # (r,) the listed rows' groups, in order
        ranks[order] = pd.Series(listed).groupby(listed).cumcount().to_numpy()
        return ranks

    @staticmethod
    def _draw_order(rng: np.random.Generator, n: int) -> np.ndarray:
        """Returns a seeded permutation.
        numpy keeps uniform draws stable across versions, but not shuffles."""
        return np.argsort(rng.random(n), kind='stable')  # (n,)

    def _measure_folds(
        self,
        table: pd.DataFrame,
        kinds: dict[str, Kind],
    ) -> dict[Regime, tuple[dict[str, Scale], ...]]:
        """Returns each fold's scales over the rows every fit of the fold sees."""
        continuous = [column for column, kind in kinds.items() if kind == 'continuous']
        columns = [column for column in continuous if column in table]  # not a dropped one
        if self.row.response_type == 'continuous':
            columns.append(self.row.response)
        scales = {'full': (self._measure_fold(table[columns]),)}
        for regime in DEALT:
            folds = table[regime].max() + 1  # dealt from fold 0
            fold_scales = []
            for fold in range(folds):
                seen = _mark_seen_rows(table, regime, fold)
                fold_scales.append(self._measure_fold(table.loc[seen, columns]))
            scales[regime] = tuple(fold_scales)
        return scales

    @staticmethod
    def _measure_fold(values: pd.DataFrame) -> dict[str, Scale]:
        scales = {}
        for column in values:
            mean = float(values[column].mean())
            sd = float(values[column].std())
            scales[column] = Scale(mean, sd)
        return scales

    def _list_correlations(self, coded: Coded) -> dict[str, tuple[str, ...]]:
        """Returns the elements of each `cor[<factor>]`.
        They are `Intercept`, then the correlated slopes."""
        correlations = {}
        for term in self.row.random_slopes:
            if term.correlated:
                elements = correlations.get(term.factor, ('Intercept',))
                correlations[term.factor] = elements + tuple(coded[term.covariate])
        return correlations

    def _assign_prior(
        self, design: dict[str, pd.Series], correlations: dict[str, tuple[str, ...]]
    ) -> dict[str, Prior]:
        """Returns the prior of each class the problem has."""
        classes = []  # brms refuses a prior on a class the model lacks
        # an ordinal model has thresholds instead, on brms's default prior
        if self.row.response_type != 'ordinal':
            classes.append('Intercept')
        if len(design) > 1:
            classes.append('b')
        classes.append('sd')
        if correlations:
            classes.append('cor')
        if self.row.response_type == 'continuous':
            classes.append('sigma')
        return {name: self.PRIOR[name] for name in classes}

    def _name_parameters(
        self,
        design: dict[str, pd.Series],
        coded: Coded,
        correlations: dict[str, tuple[str, ...]],
        levels: dict[str, tuple],
    ) -> tuple[str, ...]:
        """Returns the global parameter names in brms's block order."""
        names = list(design)
        if self.row.response_type == 'ordinal':  # the thresholds replace `Intercept`
            categories = len(levels[self.row.response])
            thresholds = [f'Intercept[{k}]' for k in range(1, categories)]
            names = thresholds + names[1:]
        for factor in self.row.grouping_factors:
            names += self._name_random_effects(factor, coded)
            if factor in correlations:
                names.append(f'cor[{factor}]')
        if self.row.response_type == 'continuous':
            names.append('sigma')
        return tuple(names)

    def _name_random_effects(self, factor: str, coded: Coded) -> list[str]:
        names = [f'sd[{factor}]']
        for term in self.row.random_slopes:
            if term.factor == factor:
                names += [f'sd[{slope}|{factor}]' for slope in coded[term.covariate]]
        return names
