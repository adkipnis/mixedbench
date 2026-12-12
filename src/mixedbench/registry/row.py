"""row.py defines the format of a `registry.csv` row: how its cells are written and read.

contents:
---------
read_csv, write_csv     a registry file, every cell a quoted string read back as written
split_list, join_list   a `;`-list cell
parts                   the columns a term `a:b` combines
SlopeTerm               a random slope, as the contract reads it
parse_stack             a `stack` cell as the loader's Stack
join_id                 a row's id from its key cells
Row                     a typed row, or the reason per refused cell
COLUMNS                 the file's columns in order
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Literal, get_args

import pandas as pd
from mixedbench.datasets import Codes, ColumnType, Levels, Stack

# =====================================================================================
# vocabularies
# =====================================================================================
# the legal values per column; `Row.refusals` refuses any other.
ResponseType = Literal['continuous', 'binary', 'count', 'binomial', 'ordinal', 'categorical']
# brms's name of a family that departs from the contract's family rule; '' keeps the rule
Family = Literal[
    'negbinomial', 'bernoulli(probit)', 'cumulative(probit)', 'Gamma(log)', 'lognormal',
    'zero_inflated_poisson', 'zero_inflated_negbinomial', 'hurdle_poisson', 'hurdle_negbinomial',
    'Beta', 'bernoulli(cloglog)', 'Gamma(identity)', 'zero_inflated_beta', 'student', 'gaussian',
    'acat', 'weibull', 'cox',
]  # fmt: skip
Verified = Literal['hand', 'high', 'second-reading']


# =====================================================================================
# csv helpers
# =====================================================================================
# every cell is a quoted string and reads back exactly as written.
def read_csv(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def write_csv(table: pd.DataFrame, path: Path) -> None:
    table.to_csv(path, index=False, quoting=csv.QUOTE_ALL)


# =====================================================================================
# cell formats
# =====================================================================================
# a cell holding more than one value writes it as text
# (;-list, an a:b term, an x|g slope, col=kind types, col=code missing codes).
COLUMN_LIST_COLUMNS = ('covariates', 'ignore')
TERM_COLUMNS = ('grouping_factors', 'interactions')


def split_list(text: str) -> tuple[str, ...]:
    """A `;`-list: `a;b` -> (a, b), the empty cell the empty list."""
    return tuple(t.strip() for t in text.split(';') if t.strip())


def join_list(values: tuple) -> str:
    """A `;`-list as `split_list` reads it: (a, b) -> `a;b`."""
    return ';'.join(str(value) for value in values)


def parts(term: str) -> tuple[str, ...]:
    """A term `a:b` names the columns it combines: a grouping factor on their combination
    (`(1|Block:Variety)`) or an interaction; a plain column is a term of one part."""
    return tuple(term.split(':'))


# a `random_slopes` term: covariate `x`, then `|` (correlated with the intercept of `g`) or `||`
# (uncorrelated), then grouping factor `g`; a name may hold spaces (`activity 1`), not at its ends
_NAME = r'[^|\s](?:[^|]*[^|\s])?'
_SLOPE_TERM = re.compile(rf'(?P<covariate>{_NAME})(?P<bars>\|\|?)(?P<factor>{_NAME})')


@dataclass(frozen=True)
class SlopeTerm:
    """A random slope as the contract reads it (never the `x|g` text)."""

    covariate: str
    factor: str  # a term of `grouping_factors`, `a:b` for a composite
    correlated: bool

    @classmethod
    def parse(cls, text: str) -> SlopeTerm:
        match = _SLOPE_TERM.fullmatch(text)
        return cls(match['covariate'], match['factor'], correlated=match['bars'] == '|')


def _parse_types(text: str) -> dict[str, ColumnType | Levels]:
    """`col=categorical;col2=ordered:a<b` -> {col: 'categorical', col2: (a, b)}:
    a declared order stands for its column's kind."""
    types = {}
    for column, kind, order in _split_types(text):
        types[column] = tuple(order.split('<')) if order else kind
    return types


def _split_types(text: str) -> list[tuple[str, str, str]]:
    """`col=kind` or `col=kind:a<b` per entry -> (col, kind, 'a<b' or '')."""
    entries = []
    for entry in split_list(text):
        column, _, declared = entry.partition('=')
        kind, _, order = declared.partition(':')
        entries.append((column.strip(), kind.strip(), order.strip()))
    return entries


# a `stack` cell: one `varying=measure:a<b<c` per measure, `times=occasion:1<2<3` and
# `idvar=unit`, every list as long as `times`
_STACK_KEYS = ('varying', 'times', 'idvar')


def parse_stack(text: str) -> Stack | None:
    """`varying=bdi:bdi.2m<bdi.4m;times=time:2<4;idvar=subject` -> a Stack; the empty cell None."""
    if text == '':
        return None
    varying = {}
    for entry in split_list(text):
        key, name, listed = _split_stack_entry(entry)
        if key == 'varying':
            varying[name] = listed
        elif key == 'times':
            timevar, times = name, listed
        else:
            idvar = name
    return Stack(varying, timevar, times, idvar)


def _split_stack_entry(entry: str) -> tuple[str, str, tuple[str, ...]]:
    """`key=name:a<b` -> (key, name, (a, b)); `idvar=name` -> ('idvar', name, ())."""
    key, _, declared = entry.partition('=')
    name, _, order = declared.partition(':')
    listed = tuple(order.split('<')) if order else ()
    return key.strip(), name.strip(), listed


def _parse_missing(text: str) -> dict[str, Codes]:
    """`dep=-9;dep=-8;score=?` -> {dep: (-9, -8), score: (?,)}: a column's second code is a
    second entry."""
    missing = {}
    for entry in split_list(text):
        column, code = _split_missing_entry(entry)
        missing[column] = (*missing.get(column, ()), code)
    return missing


def _split_missing_entry(entry: str) -> tuple[str, str]:
    """`column=code` -> (column, code)."""
    column, _, code = entry.partition('=')
    return column.strip(), code.strip()


# =====================================================================================
# row class
# =====================================================================================
def join_id(source: str, object: str, model_index: int | str) -> str:
    """A row's id, which names its problem: `<source>/<object>/<model_index>`."""
    return f'{source}/{object}/{model_index}'


@dataclass(frozen=True)
class Row:
    """One row of `registry.csv`, its fields are the file's columns.
    A scalar cell stays a string, the empty cell is `''`."""

    # identity; `tier`, `sources`, `reader` and `license` are filled by the merge
    source: str
    tier: str
    sources: tuple[str, ...]  # `source:object` of every duplicate folded in, the row's own first
    object: str
    reader: str
    license: str
    model_index: int
    # the documented model, every name a column of the loaded table or a term of them
    response: str
    response_type: ResponseType
    trials: str
    family: Family | Literal['']
    grouping_factors: tuple[str, ...]
    covariates: tuple[str, ...]
    interactions: tuple[str, ...]
    random_slopes: tuple[SlopeTerm, ...]
    ignore: tuple[str, ...]
    types: dict[str, ColumnType | Levels]
    stack: Stack | None  # a wide table's long form; None loads the object as it is
    missing: dict[str, Codes]  # per column of the table, the values that stand for a missing one
    formula: str
    documented_prior: str
    published_model: str
    # bookkeeping
    domain: str
    confidence: str
    verified: Verified
    notes: str

    @property
    def id(self) -> str:
        return join_id(self.source, self.object, self.model_index)

    @classmethod
    def parse(cls, cells: dict[str, str]) -> Row:
        refusals = cls.refusals(cells)
        if refusals:
            key = ' '.join(cells[c] for c in ('source', 'object', 'model_index'))
            raise ValueError('; '.join(f'registry row {key}, column {c}: {r}' for c, r in refusals))
        typed = dict(cells)
        for column in ('sources', *COLUMN_LIST_COLUMNS, *TERM_COLUMNS):
            typed[column] = split_list(cells[column])
        typed['model_index'] = int(cells['model_index'])
        typed['types'] = _parse_types(cells['types'])
        typed['stack'] = parse_stack(cells['stack'])
        typed['missing'] = _parse_missing(cells['missing'])
        typed['random_slopes'] = tuple(
            SlopeTerm.parse(t) for t in split_list(cells['random_slopes'])
        )
        return cls(**typed)

    @staticmethod
    def refusals(cells: dict[str, str]) -> list[tuple[str, str]]:
        """(column, reason) per refused cell."""
        factors = split_list(cells['grouping_factors'])
        covariates = split_list(cells['covariates'])
        interactions = split_list(cells['interactions'])
        refusals = []
        if not cells['model_index'].isdigit():
            refusals.append(('model_index', f'not an integer: {cells["model_index"]}'))
        if cells['response_type'] not in get_args(ResponseType):
            refusals.append(('response_type', f'not a response type: {cells["response_type"]}'))
        if cells['family'] not in ('', *get_args(Family)):
            refusals.append(('family', f'not a family: {cells["family"]}'))
        for _, kind, order in _split_types(cells['types']):
            if kind not in get_args(ColumnType):
                refusals.append(('types', f'not a column type: {kind}'))
            elif order and kind != 'ordered':
                refusals.append(('types', f'an order on a {kind} column'))
        for column, terms in (('grouping_factors', factors), ('interactions', interactions)):
            for term in terms:
                if '' in parts(term):
                    refusals.append((column, f'a term with an empty part: {term}'))
        # a slope term is `x|g` or `x||g`, `x` a covariate and `g` a grouping factor of its row
        slopes = []
        for text in split_list(cells['random_slopes']):
            if _SLOPE_TERM.fullmatch(text) is None:
                refusals.append(('random_slopes', f'not a slope term: {text}'))
                continue
            slope = SlopeTerm.parse(text)
            slopes.append(slope)
            if slope.covariate not in covariates:
                refusals.append(('random_slopes', f'{slope.covariate} is not a covariate'))
            if slope.factor not in factors:
                refusals.append(('random_slopes', f'{slope.factor} is not a grouping factor'))
        for factor in factors:
            kinds = {slope.correlated for slope in slopes if slope.factor == factor}
            if len(kinds) == 2:
                refusals.append(('random_slopes', f'{factor} mixes | and || slopes'))
        for term in interactions:
            for part in parts(term):
                if part != '' and part not in covariates:
                    refusals.append(('interactions', f'{part} is not a covariate'))
        # a column is a grouping factor or a covariate, never both;
        # but a part of a composite factor may be a covariate
        for factor in factors:
            if factor in covariates:
                refusals.append(('grouping_factors', f'{factor} is also a covariate'))
        # a model never takes its response as a covariate
        if cells['response'] in covariates:
            refusals.append(('covariates', f'{cells["response"]} is also the response'))
        refusals += Row._refuse_stack(cells['stack'])
        for entry in split_list(cells['missing']):
            if '' in _split_missing_entry(entry):
                refusals.append(('missing', f'not a column and its code: {entry}'))
        if cells['verified'] not in get_args(Verified):
            refusals.append(('verified', f'not a verification: {cells["verified"]}'))
        return refusals

    @staticmethod
    def _refuse_stack(text: str) -> list[tuple[str, str]]:
        """A stack names `times` and `idvar` once and at least one `varying`, each list as long
        as `times`, every name filled and no time twice."""
        if text == '':
            return []
        refusals = []
        entries = []
        keys = []
        for entry in split_list(text):
            key, name, listed = _split_stack_entry(entry)
            entries.append((key, name, listed))
            keys.append(key)
            if key not in _STACK_KEYS:
                refusals.append(('stack', f'not a stack key: {key}'))
            elif name == '' or '' in listed:
                refusals.append(('stack', f'an empty name: {entry}'))
        for key in _STACK_KEYS:
            if key not in keys:
                refusals.append(('stack', f'{key} missing'))
            elif key != 'varying' and keys.count(key) > 1:
                refusals.append(('stack', f'{key} repeated'))
        if keys.count('times') != 1:
            return refusals
        [times] = [listed for key, _, listed in entries if key == 'times']
        for key, name, listed in entries:
            if key == 'varying' and len(listed) != len(times):
                refusals.append(('stack', f'{name} lists {len(listed)} columns for {len(times)} times'))  # fmt: skip
        for time in sorted(set(times)):
            if times.count(time) > 1:
                refusals.append(('stack', f'a repeated time: {time}'))
        return refusals


# the file's ordered columns; the merge writes them in this order (pipeline/schema.py)
COLUMNS: tuple[str, ...] = tuple(f.name for f in fields(Row))
