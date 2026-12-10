"""The registry row (#24): the package is the one reader of a `registry.csv` row, so the
contract and the survey's merge never parse a cell themselves."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
from mixedbench import registry
from mixedbench.datasets import Stack
from mixedbench.registry.row import Row, SlopeTerm, parts, read_csv, write_csv

from .conftest import installed_row


def test_the_dialect_round_trips_an_empty_cell_and_a_cell_with_a_comma(tmp_path: Path) -> None:
    """Every cell is a quoted string and the empty cell stays `''`, never NaN: a `notes` cell
    may hold commas and quotes, and `Row.parse` reads an empty `family` as the rule."""
    table = pd.DataFrame({'family': ['', 'student'], 'notes': ['a, "b"', '']})
    write_csv(table, tmp_path / 'rows.csv')
    assert read_csv(tmp_path / 'rows.csv').equals(table)


def test_an_installed_row_has_its_lists_split_and_its_types_as_a_mapping() -> None:
    """lme4 VerbAgg #1 fills every list column: two folded sources, two grouping factors, six
    interactions, an ignored column declared ordered."""
    row = installed_row('lme4/VerbAgg/1')
    assert row.sources == ('lme4:VerbAgg', 'mixedmodels_jl:verbagg.arrow')
    assert row.response_type == 'binary'
    assert row.grouping_factors == ('id', 'item')
    assert row.covariates == ('Anger', 'Gender', 'btype', 'situ')
    assert row.interactions[:2] == ('Anger:Gender', 'Anger:btype')
    assert len(row.interactions) == 6
    assert row.ignore == ('resp',)
    assert row.types == {'resp': 'ordered'}
    assert row.trials == row.family == ''


def test_a_composite_term_splits_into_its_parts() -> None:
    """nlme Alfalfa's whole plots are `Block:Variety`, no column of the table: the term keeps
    its name and `parts` gives the columns it combines."""
    row = installed_row('nlme/Alfalfa/1')
    assert row.grouping_factors == ('Block', 'Block:Variety')
    assert parts(row.grouping_factors[1]) == ('Block', 'Variety')


def verb_agg_cells() -> dict[str, str]:
    cells = read_csv(registry.path('registry.csv'))
    return cells[cells['object'] == 'VerbAgg'].iloc[0].to_dict()


@pytest.mark.parametrize(
    'column, text, reason',
    [
        ('model_index', 'one', 'not an integer: one'),
        ('response_type', 'gaussian', 'not a response type: gaussian'),
        ('family', 'poisson', 'not a family: poisson'),  # the rule is the empty cell
        ('types', 'resp=factor', 'not a column type: factor'),
        ('types', 'resp', 'not a column type: '),
        ('types', 'resp=categorical:no<yes', 'an order on a categorical column'),
        ('interactions', 'Anger:', 'a term with an empty part: Anger:'),
        ('grouping_factors', 'id;:item', 'a term with an empty part: :item'),
        ('random_slopes', 'Anger', 'not a slope term: Anger'),
        ('random_slopes', 'Anger|||id', 'not a slope term: Anger|||id'),
        ('random_slopes', 'Anger | id', 'not a slope term: Anger | id'),
        ('verified', 'yes', 'not a verification: yes'),
        ('verified', '', 'not a verification: '),  # required: every row says why it is in
        # a cell checked against another column of its row
        ('random_slopes', 'resp|id', 'resp is not a covariate'),
        ('random_slopes', 'Anger|Gender', 'Gender is not a grouping factor'),
        ('random_slopes', 'Anger|id;Gender||id', 'id mixes | and || slopes'),  # two intercepts
        ('interactions', 'Anger:resp', 'resp is not a covariate'),
        ('grouping_factors', 'id;item;Anger', 'Anger is also a covariate'),
        ('covariates', 'Anger;Gender;btype;situ;r2', 'r2 is also the response'),
        # a stack is one `varying` per measure, `times` and `idvar`, every list as long as `times`
        ('stack', 'varying=bdi:a<b;times=t:1<2;idvar=id;sep=.', 'not a stack key: sep'),
        ('stack', 'times=t:1<2;idvar=id', 'varying missing'),
        ('stack', 'varying=bdi:a<b;idvar=id', 'times missing'),
        ('stack', 'varying=bdi:a<b;times=t:1<2', 'idvar missing'),
        ('stack', 'varying=bdi:a<b;times=t:1<2;times=t:1<2;idvar=id', 'times repeated'),
        ('stack', 'varying=bdi:a<b<c;times=t:1<2;idvar=id', 'bdi lists 3 columns for 2 times'),
        ('stack', 'varying=bdi:<b;times=t:1<2;idvar=id', 'an empty name: varying=bdi:<b'),
        ('stack', 'varying=bdi:a<b;times=t:1<1;idvar=id', 'a repeated time: 1'),
        # a missing code is `column=code`, both filled
        ('missing', 'dep', 'not a column and its code: dep'),
        ('missing', 'dep=', 'not a column and its code: dep='),
        ('missing', 'dep=-9;=-9', 'not a column and its code: =-9'),
    ],
)
def test_a_cell_the_grammar_refuses_raises_naming_the_row_and_the_column(
    column: str, text: str, reason: str
) -> None:
    """The merge keeps such a cell out of the registry; a hand edit or a scratch registry can
    still carry one, and the reader must say where instead of returning a wrong row."""
    cells = verb_agg_cells() | {column: text}
    with pytest.raises(ValueError) as info:
        Row.parse(cells)
    key = f'lme4 VerbAgg {cells["model_index"]}'  # the row as the file names it
    assert str(info.value) == f'registry row {key}, column {column}: {reason}'


def test_a_row_carries_its_slope_terms_structured_and_its_verification() -> None:
    """The contract reads a random slope as a covariate, a factor and whether it is correlated
    with the factor's intercept, never the `x|g` text (ADR 0001); `x||g` is uncorrelated and a
    composite factor stays one term."""
    slopes = 'Anger|id;btype||item;situ|id:item'
    factors = 'id;item;id:item'
    cells = verb_agg_cells() | {
        'grouping_factors': factors,
        'random_slopes': slopes,
        'verified': 'hand',
    }
    row = Row.parse(cells)
    assert row.random_slopes == (
        SlopeTerm(covariate='Anger', factor='id', correlated=True),
        SlopeTerm(covariate='btype', factor='item', correlated=False),
        SlopeTerm(covariate='situ', factor='id:item', correlated=True),
    )
    assert row.verified == 'hand'


def test_a_declared_order_parses_into_the_columns_levels_lowest_first() -> None:
    """A text column loads its levels in alphabetical order, so `types` declares the order of
    an ordinal one (#167); the loader builds it into the column's dtype."""
    cells = verb_agg_cells() | {'types': 'resp=ordered:no<perhaps<yes'}
    row = Row.parse(cells)
    assert row.types == {'resp': ('no', 'perhaps', 'yes')}


def test_a_stack_cell_parses_into_its_measures_its_occasion_and_its_unit() -> None:
    """A wide table's row declares its stack (ADR 0007): the columns of each measure in
    occasion order, the occasion column with its values and the unit column, named after the
    arguments of R's `stats::reshape`; the loader stacks by it and the blank cell is no stack."""
    cell = 'varying=bdi:bdi.2m<bdi.4m;varying=wt:wt2<wt4;times=time:2<4;idvar=subject'
    row = Row.parse(verb_agg_cells() | {'stack': cell})
    assert row.stack == Stack(
        varying={'bdi': ('bdi.2m', 'bdi.4m'), 'wt': ('wt2', 'wt4')},
        timevar='time',
        times=('2', '4'),
        idvar='subject',
    )
    assert Row.parse(verb_agg_cells() | {'stack': ''}).stack is None


def test_a_slope_on_a_column_whose_name_has_spaces_is_one_covariate() -> None:
    """Some loaded tables name a column with spaces (goldstein_msm `activity 1`); the term's
    bars, not whitespace, separate the covariate from the factor."""
    covariates = 'activity 1;Age centered about 13 years'
    slopes = 'activity 1|id;Age centered about 13 years||item'
    cells = verb_agg_cells() | {
        'covariates': covariates,
        'random_slopes': slopes,
        'interactions': '',
    }
    row = Row.parse(cells)
    assert row.random_slopes == (
        SlopeTerm(covariate='activity 1', factor='id', correlated=True),
        SlopeTerm(covariate='Age centered about 13 years', factor='item', correlated=False),
    )


def test_a_row_names_its_problem() -> None:
    """The problem id is the row's: the contract, the admission and the candidate test key on
    it, so it is written once."""
    row = installed_row('lme4/VerbAgg/1')
    assert row.id == 'lme4/VerbAgg/1'


def test_a_missing_cell_parses_into_each_columns_codes() -> None:
    """A source may write a missing value as an ordinary one, which the row declares per
    column of its table (#210); a column's second code is a second entry, the loader reads
    each as missing and the blank cell declares none."""
    row = Row.parse(verb_agg_cells() | {'missing': 'dep=-9;dep=-8;score=?'})
    assert row.missing == {'dep': ('-9', '-8'), 'score': ('?',)}
    assert Row.parse(verb_agg_cells() | {'missing': ''}).missing == {}
