"""fits.csv: a registry row's fit read as its variance components, R² and ICC per factor."""

import math
from typing import get_args

import pandas as pd
import pytest
from mixedbench.contract import FAMILY
from mixedbench.frequentist import Family, Fit, Term
from mixedbench.registry.installed import Preparations
from mixedbench.registry.row import read_csv, write_csv
from pipeline.fits import (
    FIT_COLUMNS,
    FIT_STATISTICS,
    RESPONSE_TYPES,
    Fitter,
    measure_fit,
)

from ..conftest import intercepts, nested
from .conftest import FIXTURES, parsed, read_rows


def test_a_fit_becomes_a_rounded_row_per_factor_beside_its_family(herds, rows):
    """measure_fit rounds the variance partition test_lme4.py checks into a row per factor.
    The contract's family rule names the family, the registry's departure rides beside it."""
    row = parsed(
        rows[0] | {'response': 'sick', 'response_type': 'binary', 'family': 'bernoulli(probit)'}
    )
    fitted = nested(sigma=None, sigma2_distribution=math.pi**2 / 3)

    first, second = measure_fit(row, fitted, herds)

    every = {
        'source': 'herds', 'object': 'herds.csv', 'model_index': 1, 'tier': 'D', 'status': 'ok',
        'message': '', 'seconds': 0.5123, 'n_obs': 14, 'family': 'bernoulli',
        'family_doc': 'bernoulli(probit)', 'sigma2_fixed': 1.0, 'sigma2_residual': None,
        'sd_eta': 1.5, 'max_abs_eta': 3.25,
    }  # fmt: skip
    for statistic in ('sigma2_random', 'sigma2_distribution', 'r2_marginal', 'r2_conditional'):
        every[statistic] = round(getattr(fitted, statistic), 4)
    assert (first, second) == (
        every | factor_row(fitted, 'herd:region', 'herd'),
        every | factor_row(fitted, 'region', 'region'),
    )


def factor_row(fitted: Fit, factor: str, name: str) -> dict:
    """A factor's statistics as fits.csv holds them, rounded from the fit's partition."""
    icc = {'icc': fitted.icc[factor], 'icc_adjusted': fitted.icc_adjusted[factor]}
    rounded = {statistic: round(value, 4) for statistic, value in icc.items()}
    return {'factor': name, 'q': 1, 'sigma2': fitted.variances[factor]} | rounded


@pytest.mark.parametrize(
    'fit',
    [
        pytest.param(Fit('error', 0.2, 'could not find function "s"'), id='an error keeps its message'),
        pytest.param(Fit('timeout', 3600.0213, 'reached elapsed time limit'), id='a timeout its seconds'),
        pytest.param(Fit('no_formula'), id='a model documented in words runs no fit'),
    ],
)  # fmt: skip
def test_a_fit_without_estimates_keeps_a_blank_row_per_registry_factor(herds, rows, fit):
    """Nothing is skipped: the consumer filters on `status`."""
    region, herd = measure_fit(parsed(rows[0]), fit, herds)

    assert (region['factor'], herd['factor']) == ('region', 'herd')
    assert (herd['status'], herd['message'], herd['seconds']) == (
        fit.status,
        fit.message,
        fit.seconds,
    )
    assert herd['family'] == 'gaussian'
    blanks = ('n_obs', *FIT_STATISTICS)
    assert [herd.get(c) for c in blanks] == [None] * len(blanks)


def test_a_fit_without_a_distribution_variance_keeps_its_components_beside_blank_shares(
    herds, rows
):
    """A Poisson fit whose null model failed keeps its status and components, but R² and ICC,
    shares of a total without σ²_d, stay blank."""
    row = parsed(rows[0] | {'response': 'cases', 'response_type': 'count', 'trials': ''})
    fitted = nested(sigma=None, sigma2_distribution=None)

    records = measure_fit(row, fitted, herds)

    shares = ('sigma2_distribution', 'r2_marginal', 'r2_conditional', 'icc', 'icc_adjusted')
    assert [record['sigma2'] for record in records] == [0.5, 1.0]
    assert {record['status'] for record in records} == {'ok'}
    assert [record[share] for record in records for share in shares] == [None] * 10


def test_the_fitted_response_types_take_the_families_lme4_fits():
    """fits.py picks the rows it fits by response type, the contract's family rule names their
    families, and lme4.py lists the families it fits: the two lists agree."""
    families = {FAMILY[response_type][0] for response_type in RESPONSE_TYPES}

    assert families == set(get_args(Family))


def single(factor: str) -> Fit:
    """A fit of one factor, its variance 1 over one intercept."""
    return nested(variances={factor: 1.0}, terms=intercepts({factor: 1.0}))


@pytest.mark.parametrize(
    ('relabeled', 'fitted', 'named'),
    [
        pytest.param({}, 'region', 'region', id='a registry factor keeps its name'),
        pytest.param({5: 'h1'}, 'herd:region', 'herd:region', id='h1 in two regions: herd groups otherwise, lme4 names it'),
        pytest.param({}, 'breed', 'breed', id='a factor the registry does not list keeps lme4 name'),
        pytest.param({}, 'factor(region)', 'factor(region)', id='an expression keeps lme4 name'),
    ],
)  # fmt: skip
def test_a_fitted_factor_takes_the_name_of_the_registry_factor_that_groups_alike(
    herds, rows, relabeled, fitted, named
):
    """lme4 names a factor by the formula's columns; the registry lists the factor that groups the
    rows alike, so that fits.csv joins dimensions.csv where the two agree."""
    table = herds.assign(herd=herds['herd'].astype(str))
    for index, label in relabeled.items():
        table.loc[index, 'herd'] = label

    [record] = measure_fit(parsed(rows[0]), single(fitted), table)

    assert record['factor'] == named


def test_a_factor_counts_the_columns_of_every_term_it_has(herds, rows):
    """`(1 + feed || herd)` is two terms of one factor, an intercept and a slope: q is 2."""
    terms = (
        Term('herd', ('(Intercept)',), (0.6,), ((1.0,),)),
        Term('herd', ('feedgrass',), (0.4,), ((1.0,),)),
    )

    fitted = nested(variances={'herd': 1.0}, terms=terms)

    [record] = measure_fit(parsed(rows[0]), fitted, herds)

    assert (record['factor'], record['q'], record['sigma2']) == ('herd', 2, 1.0)


def merged_herds(
    merger, formula: str, counted: str = '', preparations: tuple[dict, ...] = ()
) -> Fitter:
    """A fitter over the scratch registry of the herds rows, the gaussian one's formula replaced:
    it fits that row and not the binomial one, unless `counted` names a formula for its cases
    as a count. The registry lists `preparations`."""
    rows = read_rows(FIXTURES / 'registry_herds.csv')
    rows[0]['formula'] = formula
    if counted:
        rows[1] |= {'response_type': 'count', 'trials': '', 'formula': counted}
    shard = merger.registry / 'shards' / 'registry_fits.csv'
    write_csv(pd.DataFrame(rows), shard)
    merger.merge(shard)
    listed = pd.DataFrame(list(preparations), columns=Preparations.COLUMNS)
    write_csv(listed, merger.registry / 'fits_preparation.csv')
    return Fitter(merger.registry, merger.loader, merger.registry / 'fits')


def test_the_collect_writes_a_row_per_factor_of_every_row_it_fits(merger):
    """One run per row with a continuous, binary or count response, its records in a directory
    of its own until the collect writes them into fits.csv in registry order."""
    fitter = merged_herds(merger, 'weight by breed, a herd nested in its region')

    fitter.run(0)
    fitter.collect()

    fits = read_csv(fitter.root / 'fits.csv')
    assert list(fits.columns) == list(FIT_COLUMNS)
    assert fits[['model_index', 'factor', 'status', 'family']].values.tolist() == [
        ['1', 'region', 'no_formula', 'gaussian'],
        ['1', 'herd', 'no_formula', 'gaussian'],
    ]


def test_the_collect_refuses_a_row_never_run(merger):
    """Every row the step fits is accounted for: a missing run is no row to leave out."""
    fitter = merged_herds(merger, 'weight by breed, a herd nested in its region')

    with pytest.raises(FileNotFoundError):
        fitter.collect()


def test_the_collect_refuses_a_record_of_other_registry_cells(merger):
    """A shard merged after a row's fit changes what the row fits, here its formula, so its
    record no longer fits the registry's row."""
    fitter = merged_herds(merger, 'weight by breed, a herd nested in its region')
    fitter.run(0)
    cells = read_csv(merger.registry / 'registry.csv')
    cells.loc[0, 'formula'] = 'weight by feed, a herd nested in its region'
    write_csv(cells, merger.registry / 'registry.csv')

    edited = Fitter(merger.registry, merger.loader, merger.registry / 'fits')

    with pytest.raises(ValueError, match='herds/herds.csv/1.*formula'):
        edited.collect()


@pytest.mark.lme4
def test_a_run_fits_the_rows_loaded_table_by_its_formula_and_family(merger):
    """The herds row's own `(1 | region/herd)` on its 14 loaded rows, beside a count row
    documented in words: the counts stay integers beside the blanks."""
    formula = 'weight ~ breed + feed + (1 | region/herd)'
    fitter = merged_herds(merger, formula, counted='cases by breed within herds')

    fitter.run(0)
    fitter.run(1)
    fitter.collect()

    fits = read_csv(fitter.root / 'fits.csv')
    assert fits[['model_index', 'factor', 'n_obs', 'family', 'q']].values.tolist() == [
        ['1', 'herd', '14', 'gaussian', '1'],
        ['1', 'region', '14', 'gaussian', '1'],
        ['2', 'herd', '', 'poisson', ''],
    ]


@pytest.mark.lme4
def test_a_run_fits_the_rows_its_source_fitted(merger):
    """A source fits a subset of the table or weights its rows by frequency:
    the seven rows without grass feed, repeated by their cases, are 27."""
    preparation = {
        'source': 'herds',
        'object': 'herds.csv',
        'model_index': '1',
        'subset': "feed != 'grass'",
        'frequency': 'cases',
        'frequency_factor': '',
        'reason': 'the grain and mixed herds, one row per case',
    }
    formula = 'weight ~ feed + (1 | herd)'
    fitter = merged_herds(merger, formula, preparations=(preparation,))

    fitter.run(0)
    fitter.collect()

    fits = read_csv(fitter.root / 'fits.csv')
    assert fits[['factor', 'n_obs']].values.tolist() == [['herd', '27']]


def test_a_preparation_names_a_row_the_step_fits(merger):
    """A preparation of a row no fit takes, mistyped or of a binomial row, would go unused."""
    preparation = {
        'source': 'herds',
        'object': 'herds.csv',
        'model_index': '2',
        'subset': "feed != 'grass'",
        'frequency': '',
        'frequency_factor': '',
        'reason': 'the binomial row, which lme4 does not fit here',
    }

    with pytest.raises(ValueError, match='herds/herds.csv/2'):
        merged_herds(merger, 'weight ~ feed + (1 | herd)', preparations=(preparation,))
