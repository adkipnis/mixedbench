"""The handoff between Python and R, offline (#65).
`Handoff.write` gives the R script a level's table and model.
`Handoff.read` and `Handoff.diagnostics` read what R left, from RDS files of recorded runs (#63)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd
import pyreadr
import pytest
from mixedbench.contract import Problem
from mixedbench.references import LEVELS
from mixedbench.references.handoff import Fit, Handoff
from mixedbench.registry.row import SlopeTerm

from .conftest import (
    ROW,
    binomial_trials,
    dropped_part,
    fixture_problem,
    gaussian_slopes,
    many_groups,
    nested_problem,
    ordinal_problem,
    squared_covariate,
)


def written_model(problem: Problem, dir: Path, settings: dict = LEVELS[0]) -> dict:
    """`input.json` as `Handoff.write` leaves it for R."""
    Handoff(problem).write(dir, settings)
    return json.loads((dir / 'input.json').read_text())


# ==============================================================================================
# write
# ==============================================================================================


def test_the_table_reaches_r_standardized_under_aliases_without_the_intercept(
    tmp_path: Path,
) -> None:
    """brms rewrites names such as `diet[b]` and `x:sex`, so R sees aliases.
    The interaction `x:sex` reaches R only through its parts, from which brms builds it (#155).
    A group's value is its code, so brms's label names the code.
    The CSV round-trips every float."""
    row = replace(ROW, interactions=('x:sex',), formula='y ~ x * sex + (1 | block)')
    problem = fixture_problem(row)
    Handoff(problem).write(tmp_path, LEVELS[0])
    # read correctly rounded, as R reads it, not by pandas' default conversion
    table = pd.read_csv(tmp_path / 'table.csv', float_precision='round_trip')
    aliases = {'y': 'y', 'x1': 'x', 'x2': 'sex', 'g1': 'block'}
    expected = problem.standardized('full')[list(aliases.values())]
    expected.columns = list(aliases)
    expected = expected.reset_index(drop=True)
    pd.testing.assert_frame_equal(table, expected, check_dtype=False, check_exact=True)
    assert table['g1'].dtype == 'int64'


def test_the_model_reaches_r_as_formula_family_prior_settings_and_seed(tmp_path: Path) -> None:
    """The seed is the first 4 bytes of sha256 of `fixture/trial/1`, modulo 2³¹."""
    assert written_model(fixture_problem(), tmp_path) == {
        'formula': 'y ~ x1 + x2 + (1 | g1)',
        'family': 'gaussian',
        'link': 'identity',
        'prior': {
            'Intercept': 'normal(0, 2.5)',
            'b': 'normal(0, 2.5)',
            'sd': 'student_t(3, 0, 2.5)',
            'sigma': 'student_t(3, 0, 2.5)',
        },
        'settings': LEVELS[0],
        'seed': 75704431,
        'summarized': [],
    }


def test_an_interaction_reaches_r_as_its_parts_aliases_a_dropped_part_only_inside_it(
    tmp_path: Path,
) -> None:
    """brms builds `w:c` from the standardized `w` and `c`, as the contract does (#155).
    The contract dropped `w`, so `w` stands only inside the product, as lme4 keeps it.
    R lists a term's variables in the order they first appear in the formula, so the term is
    written as R labels it: `c` (`x4`) stands alone before `w` (`x3`)."""
    model = written_model(dropped_part(), tmp_path)
    assert model['formula'] == 'y ~ x1 + x2 + x4 + x4:x3 + (1 | g1)'
    assert list(pd.read_csv(tmp_path / 'table.csv').columns) == ['y', 'x1', 'x2', 'x3', 'x4', 'g1']


def test_an_interaction_with_a_repeated_part_reaches_r_as_its_product(tmp_path: Path) -> None:
    """R collapses the term `x1:x1` to `x1`, so brms would fit no square (#190)."""
    model = written_model(squared_covariate(), tmp_path)
    assert model['formula'] == 'y ~ x1 + x2 + I(x1*x1) + (1 | g1)'


def test_a_binomial_response_reaches_r_with_its_trials(tmp_path: Path) -> None:
    """brms reads a binomial's trials from the formula, `y | trials(n)`, with `n` aliased."""
    handoff = Handoff(binomial_trials())
    handoff.write(tmp_path, LEVELS[0])
    model = json.loads((tmp_path / 'input.json').read_text())
    table = pd.read_csv(tmp_path / 'table.csv')
    assert model['formula'] == 'y | trials(n) ~ x1 + (x1 | g1)'
    assert handoff.aliases == {'y': 'deaths', 'n': 'animals', 'x1': 'dose', 'g1': 'farm'}
    assert list(table.columns) == ['y', 'n', 'x1', 'g1']


def test_a_1_stands_only_where_no_covariate_or_slope_does(tmp_path: Path) -> None:
    """brms implies both intercepts, as in `y ~ x + (x | g)`.
    So the formula writes a `1` only for a model without covariates or a factor without slopes."""
    row = replace(ROW, covariates=(), formula='y ~ 1 + (1 | block)')
    model = written_model(fixture_problem(row), tmp_path)
    assert model['formula'] == 'y ~ 1 + (1 | g1)'


def test_a_slope_on_a_categorical_covariate_takes_all_its_contrast_columns(
    tmp_path: Path,
) -> None:
    """`diet` of three levels is coded `diet[b]` and `diet[c]`, aliased `x1` and `x2`."""
    table = pd.DataFrame(
        {'block': list('ABCDEF') * 2, 'diet': ['a', 'b', 'c'] * 4, 'y': np.arange(12.0)}
    )
    for bars, term in (('|', '(x1 + x2 | g1)'), ('||', '(x1 + x2 || g1)')):
        row = replace(
            ROW,
            covariates=('diet',),
            random_slopes=(SlopeTerm.parse(f'diet{bars}block'),),
            formula=f'y ~ diet + (1 + diet {bars} block)',
        )
        model = written_model(Problem.build(row, table), tmp_path)
        assert model['formula'] == f'y ~ x1 + x2 + {term}'


def test_an_ordinal_models_thresholds_take_brms_default_prior(tmp_path: Path) -> None:
    """The contract states no threshold prior, so no `Intercept` class reaches brms."""
    model = written_model(ordinal_problem(), tmp_path)
    assert model['formula'] == 'y ~ x1 + (1 | g1)'
    assert (model['family'], model['link']) == ('cumulative', 'logit')
    assert list(model['prior']) == ['b', 'sd']


def test_r_summarizes_the_random_effects_of_a_factor_above_1000_groups(tmp_path: Path) -> None:
    """Full draws of 20,000 groups would be a file of gigabytes.
    So R keeps per-effect summaries of such a factor instead.
    1,000 groups still keep their draws."""
    for groups, summarized in ((1000, []), (1001, ['g1'])):
        model = written_model(many_groups(groups), tmp_path)
        assert model['summarized'] == summarized


def aliased(table: pd.DataFrame) -> pd.DataFrame:
    """The fixture problem's model columns under their aliases, without the table's index."""
    aliases = {'y': 'y', 'x1': 'x', 'x2': 'sex', 'g1': 'block'}
    renamed = table[list(aliases.values())]
    renamed.columns = list(aliases)
    return renamed.reset_index(drop=True)


@pytest.mark.parametrize(
    'fit, predicts',
    [
        pytest.param(Fit('reveal', 1, level=2, replication=3), 'test', id='a reveal level above 0 predicts the test rows'),
        pytest.param(Fit('reveal', 1), 'held', id='reveal level 0 predicts every held row'),
        pytest.param(Fit('groups', 3), 'held', id='a groups fold predicts every held row'),
    ],
)  # fmt: skip
def test_a_fit_reaches_r_as_its_seen_rows_then_its_predicted_rows_without_a_response(
    fit: Fit, predicts: str, tmp_path: Path
) -> None:
    """R fits the rows `standardized` shows the fit and predicts the rows its fold holds out:
    every one at level 0, and above it the test rows, which every level predicts alike.
    The predicted rows' response stays blank, so no fit reads it."""
    problem = fixture_problem()
    Handoff(problem, fit).write(tmp_path, LEVELS[0])
    table = pd.read_csv(tmp_path / 'table.csv', float_precision='round_trip')
    seen = problem.standardized(fit.regime, fit.fold, fit.level, fit.replication)
    held = problem.held(fit.regime, fit.fold)
    if predicts == 'test':
        held = held[problem.table.loc[held.index, 'test']]
    expected = pd.concat([aliased(seen), aliased(held).assign(y=np.nan)], ignore_index=True)
    expected['seen'] = [True] * len(seen) + [False] * len(held)
    pd.testing.assert_frame_equal(table, expected, check_dtype=False, check_exact=True)


# ==============================================================================================
# read
# ==============================================================================================

FIXTURES = Path(__file__).parent / 'fixtures'


def raw_draws(fixture: str) -> pd.DataFrame:
    """`draws.rds` of a recorded fixture, as brms named it."""
    return pyreadr.read_r(FIXTURES / fixture / 'draws.rds')[None]


def test_brms_draws_read_back_under_the_contracts_global_names_in_order() -> None:
    """Renamed by brms's label, never by position: `sd_g2__Intercept` is the composite's `sd`.
    `chain` and `draw` count from 0, `draw` within its chain."""
    draws = Handoff(nested_problem()).read(FIXTURES / 'nested')['globals']
    raw = raw_draws('nested')
    assert list(draws.columns) == [
        'chain',
        'draw',
        'Intercept',
        'x',
        'sd[block]',
        'sd[block:plot]',
    ]
    assert draws['chain'].tolist() == (raw['chain'] - 1).tolist()
    assert draws['draw'].tolist() == (raw['iteration'] - 1).tolist()
    assert sorted(set(draws['chain'])) == [0, 1, 2, 3]
    assert draws['Intercept'].tolist() == raw['b_Intercept'].tolist()
    assert draws['sd[block:plot]'].tolist() == raw['sd_g2__Intercept'].tolist()
    assert (draws.dtypes.iloc[2:] == 'float64').all()


def test_slopes_and_correlation_pairs_read_back_by_brms_label() -> None:
    """brms orders `school`'s six pairs column by column, the contract row by row.
    So `cor[school][Intercept,age]` is read from `cor_g1__Intercept__x3`, brms's fourth pair."""
    problem = gaussian_slopes(correlated=True)
    draws = Handoff(problem).read(FIXTURES / 'gaussian_correlated')['globals']
    raw = raw_draws('gaussian_correlated')
    assert list(draws.columns) == [
        'chain',
        'draw',
        'Intercept',
        'dose',
        'sex',
        'age',
        'sd[school]',
        'sd[dose|school]',
        'sd[sex|school]',
        'sd[age|school]',
        'cor[school][Intercept,dose]',
        'cor[school][Intercept,sex]',
        'cor[school][Intercept,age]',
        'cor[school][dose,sex]',
        'cor[school][dose,age]',
        'cor[school][sex,age]',
        'sigma',
    ]
    assert draws['sd[age|school]'].tolist() == raw['sd_g1__x3'].tolist()
    assert draws['cor[school][Intercept,age]'].tolist() == raw['cor_g1__Intercept__x3'].tolist()
    assert draws['cor[school][dose,sex]'].tolist() == raw['cor_g1__x1__x2'].tolist()


def test_an_interaction_reads_back_by_the_label_r_gives_its_term() -> None:
    """`c` (`x4`) stands alone in the formula before `w` (`x3`) appears, so R labels `w:c`'s term
    `x4:x3` and brms's draw is `b_x4:x3` (#155). Recorded by `run.R` from `Handoff.write` of
    `dropped_part()`, at 100 warmup and 10 draws per chain."""
    draws = Handoff(dropped_part()).read(FIXTURES / 'dropped_part')['globals']
    assert list(draws.columns) == ['chain', 'draw', 'Intercept', 'x', 'sex', 'c', 'w:c', 'sd[block]', 'sigma']  # fmt: skip
    assert draws['w:c'].tolist() == raw_draws('dropped_part')['b_x4:x3'].tolist()


def test_an_interaction_with_a_repeated_part_reads_back_by_its_brms_label() -> None:
    """brms labels the term `I(x1*x1)` as `b_Ix1MUx1` (#190). Recorded by `run.R` from
    `Handoff.write` of `squared_covariate()`, at 100 warmup and 10 draws per chain."""
    draws = Handoff(squared_covariate()).read(FIXTURES / 'squared')['globals']
    assert draws['x:x'].tolist() == raw_draws('squared')['b_Ix1MUx1'].tolist()


def test_ordinal_thresholds_read_back_as_intercept_k() -> None:
    """brms names a threshold `b_Intercept[k]`.
    The contract drops the `b_`, as for every fixed effect.
    The thresholds lead the global draws in `k`'s order."""
    draws = Handoff(ordinal_problem()).read(FIXTURES / 'ordinal')['globals']
    assert list(draws.columns) == [
        'chain',
        'draw',
        'Intercept[1]',
        'Intercept[2]',
        'Intercept[3]',
        'x',
        'sd[judge]',
    ]
    assert draws['Intercept[2]'].tolist() == raw_draws('ordinal')['b_Intercept[2]'].tolist()


def test_random_effects_read_back_by_brms_label_in_factor_slope_and_group_order() -> None:
    """`r_g1[7,x3]` is the `age` slope of school 7.
    A factor of at most 1,000 groups keeps its full draws.
    So `locals` holds every factor, and no summary is written."""
    files = Handoff(gaussian_slopes(correlated=True)).read(FIXTURES / 'gaussian_correlated')
    effects = ['school', 'dose|school', 'sex|school', 'age|school']
    assert list(files) == ['globals', 'locals']
    assert list(files['locals'].columns) == [
        'chain',
        'draw',
        *[f'r[{effect}][{j}]' for effect in effects for j in range(12)],
    ]
    raw = raw_draws('gaussian_correlated')
    assert files['locals']['r[age|school][7]'].tolist() == raw['r_g1[7,x3]'].tolist()
    assert files['locals']['chain'].tolist() == files['globals']['chain'].tolist()


def test_the_random_effects_of_nested_factors_follow_factor_order() -> None:
    """The composite `block:plot` is aliased `g2`, so `r_g2[10,Intercept]` is its group 10."""
    draws = Handoff(nested_problem()).read(FIXTURES / 'nested')['locals']
    assert list(draws.columns) == [
        'chain',
        'draw',
        *[f'r[block][{j}]' for j in range(6)],
        *[f'r[block:plot][{j}]' for j in range(18)],
    ]
    assert draws['r[block:plot][10]'].tolist() == raw_draws('nested')['r_g2[10,Intercept]'].tolist()


def test_a_factor_above_1000_groups_reads_back_as_summaries_without_draws() -> None:
    """Recorded by `run.R` from `Handoff.write` of `many_groups()`,
    at 100 warmup and 10 draws per chain.
    `subject`'s 1,001 groups reach Python as summaries only, so there is no `locals` file."""
    files = Handoff(many_groups()).read(FIXTURES / 'many_groups')
    raw = pyreadr.read_r(FIXTURES / 'many_groups' / 'locals_summary.rds')[None]
    summary = files['locals_summary']
    assert list(files) == ['globals', 'locals_summary']
    assert list(summary.columns) == ['name', 'mean', 'sd', 'q5', 'q25', 'q50', 'q75', 'q95']
    assert summary['name'].tolist() == [f'r[subject][{j}]' for j in range(1001)]
    row = raw.set_index('variable').loc['r_g1[1000,Intercept]']
    assert summary.iloc[1000, 1:].tolist() == row.tolist()


CHAINS = pd.DataFrame({
    'chain': [1, 2], 'metric': ['diag_e', 'diag_e'], 'divergences': [0, 3], 'treedepth_hits': [2, 0], 'ebfmi': [0.9, 1.1],
    'step_size': [0.31, 0.27], 'leapfrog_steps': [7012.0, 6890.0], 'acceptance': [0.86, 0.91],
    'warmup_seconds': [4.2, 3.9], 'sampling_seconds': [3.1, 3.4],
})  # fmt: skip
SUMMARY = pd.DataFrame({
    'variable': ['sigma', 'sd_g1__Intercept', 'b_x2', 'b_x1', 'b_Intercept'],
    'rhat': [1.0, 1.02, 1.001, 1.002, 1.003], 'ess_bulk': [1200.0, 320.0, 900.0, 800.0, 700.0],
    'ess_tail': [1100.0, 410.0, 950.0, 850.0, 750.0],
})  # fmt: skip


def recorded_diagnostics(dir: Path, summary: pd.DataFrame, problem: Problem | None = None) -> dict:
    """`Handoff.diagnostics` of the fixture problem, or of `problem`, from files written as
    run.R writes them."""
    pyreadr.write_rds(dir / 'summary.rds', summary)
    pyreadr.write_rds(dir / 'chains.rds', CHAINS)
    meta = pd.DataFrame(
        {'rhat_locals': [1.003], 'ess_bulk_locals': [450.0], 'ess_tail_locals': [520.0]}
    )
    pyreadr.write_rds(dir / 'meta.rds', meta)
    return Handoff(problem or fixture_problem()).diagnostics(dir)


def picked(diagnostics: dict, keys: tuple[str, ...]) -> dict:
    return {key: diagnostics[key] for key in keys}


def test_diagnostics_read_back_as_the_worst_over_parameters_with_nan_kept(tmp_path: Path) -> None:
    """posterior gives NA for the R-hat and ESS of constant draws, and for the tail ESS of
    non-finite ones.
    Skipped by the largest or smallest, an NA would let the bar pass.
    Divergences and tree-depth hits add up over the chains."""
    nan = float('nan')
    summary = pd.DataFrame({
        'variable': ['b_Intercept', 'b_x1', 'b_x2', 'sd_g1__Intercept', 'sigma'],
        'rhat': [1.001, nan, 1.0, 1.002, 1.0], 'ess_bulk': [900.0, 500.0, 1000.0, 700.0, 1200.0],
        'ess_tail': [800.0, 600.0, 1000.0, nan, 1100.0],
    })  # fmt: skip
    diagnostics = recorded_diagnostics(tmp_path, summary)
    assert np.isnan(diagnostics['rhat'])
    assert np.isnan(diagnostics['ess_tail'])
    keys = (
        'ess_bulk', 'divergences', 'treedepth_hits', 'ebfmi', 'rhat_locals', 'ess_bulk_locals',
        'ess_tail_locals',
    )  # fmt: skip
    assert picked(diagnostics, keys) == {
        'ess_bulk': 500.0,
        'divergences': 3,
        'treedepth_hits': 2,
        'ebfmi': [0.9, 1.1],
        'rhat_locals': 1.003,
        'ess_bulk_locals': 450.0,
        'ess_tail_locals': 520.0,
    }


def test_diagnostics_name_each_global_parameters_rhat_and_ess_by_the_contract(
    tmp_path: Path,
) -> None:
    """A run that ends at the bar keeps no draws, so its record names the slowest parameters.
    Renamed by brms's label, never by position: `SUMMARY` lists them in reverse,
    and they come back in the contract's order."""
    parameters = recorded_diagnostics(tmp_path, SUMMARY)['by_parameter']
    assert list(parameters) == ['Intercept', 'x', 'sex', 'sd[block]', 'sigma']
    assert parameters == {
        'Intercept': {'rhat': 1.003, 'ess_bulk': 700.0, 'ess_tail': 750.0},
        'x': {'rhat': 1.002, 'ess_bulk': 800.0, 'ess_tail': 850.0},
        'sex': {'rhat': 1.001, 'ess_bulk': 900.0, 'ess_tail': 950.0},
        'sd[block]': {'rhat': 1.02, 'ess_bulk': 320.0, 'ess_tail': 410.0},
        'sigma': {'rhat': 1.0, 'ess_bulk': 1200.0, 'ess_tail': 1100.0},
    }


def test_diagnostics_name_an_interaction_with_a_repeated_part_by_the_contract(
    tmp_path: Path,
) -> None:
    """A reference run of `age:age` raised here before writing its record (#190).
    `summary.rds` is recorded with `squared/draws.rds`."""
    summary = pyreadr.read_r(FIXTURES / 'squared' / 'summary.rds')[None]
    parameters = recorded_diagnostics(tmp_path, summary, squared_covariate())['by_parameter']
    assert list(parameters) == ['Intercept', 'x', 'sex', 'x:x', 'sd[block]', 'sigma']


def test_a_brms_global_the_contract_does_not_name_still_counts_toward_the_bar(
    tmp_path: Path,
) -> None:
    """The bar reads every global R summarized, as before the record named them.
    Only the record of each parameter keeps to the contract's names."""
    unnamed = pd.DataFrame(
        {'variable': ['b_x3'], 'rhat': [1.2], 'ess_bulk': [40.0], 'ess_tail': [30.0]}
    )
    diagnostics = recorded_diagnostics(tmp_path, pd.concat([SUMMARY, unnamed]))
    assert picked(diagnostics, ('rhat', 'ess_bulk', 'ess_tail')) == {
        'rhat': 1.2,
        'ess_bulk': 40.0,
        'ess_tail': 30.0,
    }
    assert list(diagnostics['by_parameter']) == ['Intercept', 'x', 'sex', 'sd[block]', 'sigma']


def test_diagnostics_keep_each_chains_step_size_leapfrog_steps_acceptance_and_seconds(
    tmp_path: Path,
) -> None:
    """Leapfrog steps per effective draw measure how hard a problem is for NUTS without wall-clock.
    A leapfrog step is one gradient evaluation (Hoffman & Gelman 2014, §4).
    R sums the steps as doubles, and they reach the record as integers."""
    diagnostics = recorded_diagnostics(tmp_path, SUMMARY)
    kept = ('step_size', 'leapfrog_steps', 'acceptance', 'warmup_seconds', 'sampling_seconds')
    assert picked(diagnostics, kept) == {
        'step_size': [0.31, 0.27],
        'leapfrog_steps': [7012, 6890],
        'acceptance': [0.86, 0.91],
        'warmup_seconds': [4.2, 3.9],
        'sampling_seconds': [3.1, 3.4],
    }
    assert {type(steps) for steps in diagnostics['leapfrog_steps']} == {int}
