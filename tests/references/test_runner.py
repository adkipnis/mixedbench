"""`runner.run` with real R (#65): a problem and a directory in, the problem's reference run
out, its global draws under the contract's names. Most tests fit a model, about ten seconds each."""

from __future__ import annotations

import json
import math
import subprocess
from dataclasses import asdict, fields
from functools import partial
from pathlib import Path

import numpy as np
import pandas as pd
import pyreadr
import pytest
from mixedbench.contract import Problem, contract_hash, digest_id
from mixedbench.references import runner
from mixedbench.references.handoff import Fit, Handoff

from .conftest import (
    binomial_trials,
    dropped_part,
    fixture_problem,
    gaussian_slopes,
    nested_problem,
    ordinal_problem,
)

FOUR_CHAINS = {chain: list(range(1000)) for chain in range(4)}  # 1,000 draws each, from 0


def problem_dir(dir: Path, problem: Problem) -> Path:
    return dir / digest_id(problem.id)


def record(dir: Path) -> dict:
    return json.loads((dir / 'run.json').read_text())


def files_in(dir: Path) -> list[str]:
    return sorted(path.name for path in dir.iterdir())


def draws_per_chain(file: Path) -> dict[int, list[int]]:
    return pd.read_parquet(file).groupby('chain')['draw'].apply(list).to_dict()


@pytest.fixture(scope='module')
def ran(tmp_path_factory: pytest.TempPathFactory) -> tuple[Problem, runner.Outcome, Path]:
    """One fit shared by the tests that read a passing run."""
    problem = fixture_problem()
    dir = tmp_path_factory.mktemp('references')
    outcome = runner.run(problem, dir)
    return problem, outcome, problem_dir(dir, problem)


@pytest.mark.brms
def test_a_passing_run_writes_4000_global_draws_over_4_chains(ran) -> None:
    problem, outcome, dir = ran
    draws = pd.read_parquet(dir / 'globals.parquet')
    assert outcome.outcome == 'passed'
    assert list(draws.columns) == ['chain', 'draw', *problem.global_draws()]
    assert draws_per_chain(dir / 'globals.parquet') == FOUR_CHAINS
    assert (draws.dtypes.iloc[2:] == 'float64').all()


@pytest.mark.brms
def test_a_run_records_its_seed_aliases_and_r_stack(ran) -> None:
    _, _, dir = ran
    written = record(dir)
    assert written['seed'] == 75704431
    assert written['aliases'] == {'y': 'y', 'x1': 'x', 'x2': 'sex', 'g1': 'block'}
    assert written['versions'] == {
        'brms': '2.23.0',
        'cmdstanr': '0.9.0',
        'posterior': '1.7.0',
        'cmdstan': '2.40.0',
    }


@pytest.mark.brms
def test_a_run_records_each_level_with_its_settings_time_and_diagnostics(ran) -> None:
    """A level records what the bar gates on, R-hat, ESS and divergences, the random effects'
    too, and for a reviewer tree depth and E-BFMI per chain."""
    _, _, dir = ran
    [level] = record(dir)['levels']
    assert (level['level'], level['outcome']) == (0, 'passed')
    assert level['settings'] == runner.LEVELS[0]
    assert level['seconds'] > 0
    assert set(PASSING) <= set(level)
    assert level['treedepth_hits'] == 0
    assert len(level['ebfmi']) == 4
    assert min(level['ebfmi']) > 0.3  # a healthy fit, above the usual warning threshold


@pytest.mark.brms
def test_a_level_records_each_chains_sampler_and_each_global_parameters_rhat_and_ess(ran) -> None:
    """Counting `bar` endings by their slowest parameters,
    and the difficulty of a problem for NUTS, read these later without a rerun (#93).
    Every iteration takes at least one leapfrog step, and the chains run within the level's time.
    brms's labels of a real fit reach the record under every global parameter's contract name."""
    problem, _, dir = ran
    [level] = record(dir)['levels']
    assert len(level['step_size']) == 4
    assert min(level['step_size']) > 0
    assert min(level['leapfrog_steps']) >= 1000
    assert 0 < min(level['acceptance']) <= max(level['acceptance']) <= 1
    seconds = np.add(level['warmup_seconds'], level['sampling_seconds'])  # per chain
    assert 0 < seconds.min() <= seconds.max() < level['seconds']
    assert list(level['by_parameter']) == list(problem.global_draws())


@pytest.mark.brms
def test_the_outcome_is_the_last_levels_references_row_and_the_record_holds_it(ran) -> None:
    """The driver's collect step reads `references.csv`'s row back from the record."""
    problem, outcome, dir = ran
    written = record(dir)
    [level] = written['levels']
    assert outcome == runner.Outcome(
        id='fixture/trial/1',
        contract_hash=contract_hash(problem),
        level=0,
        outcome='passed',
        rhat=level['rhat'],
        ess_bulk=level['ess_bulk'],
        ess_tail=level['ess_tail'],
        divergences=0,
        brms='2.23.0',
        cmdstan='2.40.0',
    )
    assert {field.name: written[field.name] for field in fields(outcome)} == asdict(outcome)


@pytest.mark.brms
def test_the_intercept_is_the_uncentered_one(ran) -> None:
    """brms samples a centered intercept and reports the uncentered `b_Intercept`. Every group of
    the fixture holds the same design rows, so least squares gives the mixed model's fixed
    effects at any variances, and the posterior mean sits on it within Monte Carlo error
    (4 standard errors at the bar's smallest bulk ESS, 400). The centered intercept is about 0,
    since `y` is z-scored, and lies far outside that."""
    problem, _, dir = ran
    draws = pd.read_parquet(dir / 'globals.parquet')
    table = problem.standardized('full')
    design = table[['Intercept', 'x', 'sex']].to_numpy()  # (n, d)
    least_squares = np.linalg.lstsq(design, table['y'].to_numpy(), rcond=None)[0][0]
    tolerance = 4 * draws['Intercept'].std() / np.sqrt(400)
    assert abs(draws['Intercept'].mean() - least_squares) < tolerance
    assert abs(least_squares) > 10 * tolerance


@pytest.mark.brms
def test_brms_builds_an_interaction_whose_part_the_contract_dropped(tmp_path: Path) -> None:
    """brms builds `w:c` from `w` and `c`, which the contract dropped, and labels it `b_x4:x3`
    (#155). Every group holds the same design rows, so the posterior mean of `w:c` sits on least
    squares over the contract's design within Monte Carlo error, as the intercept's does."""
    problem = dropped_part()
    outcome = runner.run(problem, tmp_path)
    draws = pd.read_parquet(problem_dir(tmp_path, problem) / 'globals.parquet')
    assert outcome.outcome == 'passed'
    assert list(draws.columns) == ['chain', 'draw', *problem.global_draws()]
    table = problem.standardized('full')
    design = table[list(problem.design)].to_numpy()  # (n, d)
    least_squares = np.linalg.lstsq(design, table['y'].to_numpy(), rcond=None)[0][-1]
    tolerance = 4 * draws['w:c'].std() / np.sqrt(400)
    assert abs(draws['w:c'].mean() - least_squares) < tolerance


@pytest.mark.brms
def test_a_pin_mismatch_raises_before_any_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No reference is made on an unpinned stack, and the refusal records nothing."""
    monkeypatch.setattr(runner, 'CMDSTAN', '2.39.0')
    with pytest.raises(RuntimeError, match="'cmdstan': '2.39.0'"):
        runner.run(fixture_problem(), tmp_path)
    assert list(tmp_path.iterdir()) == []


# ==============================================================================================
# the ladder and the ends of a run
# ==============================================================================================


def test_the_ladder_runs_four_chains_at_every_level_and_stores_4000_draws() -> None:
    """ADR 0004's ladder runs four chains in parallel at every level.
    Level 1 warms up longer at a higher adapt_delta.
    Level 2 also deepens the trees and samples 2,000 draws per chain, thinned by 2.
    So every level stores 4,000 draws.
    Level 3 is level 2 with the dense metric."""
    level_2 = {
        'chains': 4,
        'cores': 4,
        'warmup': 4000,
        'draws': 2000,
        'thin': 2,
        'adapt_delta': 0.99,
        'max_treedepth': 12,
        'metric': 'diag_e',
    }
    assert runner.LEVELS == {
        0: {
            'chains': 4,
            'cores': 4,
            'warmup': 1000,
            'draws': 1000,
            'thin': 1,
            'adapt_delta': 0.8,
            'max_treedepth': 10,
            'metric': 'diag_e',
        },
        1: {
            'chains': 4,
            'cores': 4,
            'warmup': 2000,
            'draws': 1000,
            'thin': 1,
            'adapt_delta': 0.9,
            'max_treedepth': 10,
            'metric': 'diag_e',
        },
        2: level_2,
        3: level_2 | {'metric': 'dense_e'},
    }


PASSING = {  # at the edge
    'rhat': 1.009,
    'ess_bulk': 400.0,
    'ess_tail': 400.0,
    'divergences': 0,
    'rhat_locals': 1.049,
    'ess_bulk_locals': 400.0,
    'ess_tail_locals': 400.0,
}


@pytest.mark.parametrize(
    'diagnostic, value',
    [
        pytest.param('rhat', 1.01, id='rhat at its threshold'),
        pytest.param('rhat', math.nan, id='rhat not computed'),
        pytest.param('ess_bulk', 399.0, id='bulk ESS below its threshold'),
        pytest.param('ess_bulk', math.nan, id='bulk ESS not computed'),
        pytest.param('ess_tail', 399.0, id='tail ESS below its threshold'),
        pytest.param('ess_tail', math.nan, id='tail ESS not computed'),
        pytest.param('divergences', 1, id='one divergence'),
        pytest.param('rhat_locals', 1.05, id='the random effects rhat at its threshold'),
        pytest.param('rhat_locals', math.nan, id='the random effects rhat not computed'),
        pytest.param('ess_bulk_locals', 399.0, id='the random effects bulk ESS below its threshold'),
        pytest.param('ess_bulk_locals', math.nan, id='the random effects bulk ESS not computed'),
        pytest.param('ess_tail_locals', 399.0, id='the random effects tail ESS below its threshold'),
        pytest.param('ess_tail_locals', math.nan, id='the random effects tail ESS not computed'),
    ],
)  # fmt: skip
def test_the_bar_fails_past_a_threshold_and_on_nan(diagnostic: str, value: float) -> None:
    """Without R. posterior gives NaN for an R-hat or ESS it could not compute,
    and a NaN that passed would make a reference of an unchecked fit."""
    assert runner._Runner._passes(PASSING)
    assert not runner._Runner._passes({**PASSING, diagnostic: value})


def tiny_levels() -> dict[int, dict]:
    """The ladder at 10 draws per chain: 40 draws hold no bulk ESS of 400, so every level
    fails the bar, quickly."""
    levels = {}
    for level, settings in runner.LEVELS.items():
        levels[level] = {**settings, 'warmup': 20, 'draws': 10 * settings['thin']}
    return levels


@pytest.mark.brms
def test_a_failed_bar_climbs_the_ladder_and_ends_as_bar_at_level_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every level gets its chance; what failed keeps its record and R's log, and no draws.
    So each level's record names its slowest parameters."""
    monkeypatch.setattr(runner, 'LEVELS', tiny_levels())
    problem = fixture_problem()
    outcome = runner.run(problem, tmp_path)
    dir = problem_dir(tmp_path, problem)
    levels = record(dir)['levels']
    assert (outcome.outcome, outcome.level) == ('bar', 3)
    assert [level['outcome'] for level in levels] == ['bar', 'bar', 'bar', 'bar']
    assert files_in(dir) == ['R.log', 'run.json']
    assert [list(level['by_parameter']) for level in levels] == [list(problem.global_draws())] * 4


@pytest.mark.brms
def test_each_level_records_the_metric_its_chains_ran_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The metric is read back from the fit, not copied from the settings, so the record
    shows that the last level ran the dense one."""
    monkeypatch.setattr(runner, 'LEVELS', tiny_levels())
    problem = fixture_problem()
    runner.run(problem, tmp_path)
    levels = record(problem_dir(tmp_path, problem))['levels']
    diagonal = ['diag_e'] * 4
    dense = ['dense_e'] * 4
    assert [level['metric'] for level in levels] == [diagonal, diagonal, diagonal, dense]


@pytest.mark.brms
def test_a_diagnostic_r_could_not_compute_is_null_in_the_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record is published, and strict JSON readers (JavaScript, jq) reject a bare NaN.
    No small fit reliably leaves posterior without an R-hat, so the NaN is set on a real fit's."""
    diagnostics = Handoff.diagnostics

    def without_rhat(handoff: Handoff, dir: Path) -> dict:
        reported = diagnostics(handoff, dir)
        reported['rhat'] = math.nan
        reported['by_parameter']['sigma']['rhat'] = math.nan
        return reported

    monkeypatch.setattr(Handoff, 'diagnostics', without_rhat)
    monkeypatch.setattr(runner, 'LEVELS', {0: tiny_levels()[0]})
    problem = fixture_problem()
    runner.run(problem, tmp_path)
    text = (problem_dir(tmp_path, problem) / 'run.json').read_text()
    written = json.loads(text)
    [level] = written['levels']
    assert 'NaN' not in text
    assert written['rhat'] is None
    assert level['rhat'] is None
    assert level['by_parameter']['sigma']['rhat'] is None


@pytest.mark.brms
def test_thinning_hides_no_divergence_from_the_bar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The nested problem at 6 blocks diverges at level 0's settings. Thinned by 2 or not, the
    same seed samples the same chains, so the bar counts the same divergences: it sees every
    iteration, not only the stored ones."""
    problem = nested_problem()
    divergences = {}
    for thin in (1, 2):
        settings = {**runner.LEVELS[0], 'draws': 2000, 'thin': thin}
        monkeypatch.setattr(runner, 'LEVELS', {0: settings})
        divergences[thin] = runner.run(problem, tmp_path / str(thin)).divergences
    assert divergences[1] > 1
    assert divergences[2] == divergences[1]


@pytest.mark.brms
def test_a_thinned_level_stores_4000_draws_numbered_within_their_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Level 2 samples 2,000 draws per chain and keeps every second; the fixture passes at
    level 0's settings, so level 0 thinned the same way stands in for it."""
    settings = {**runner.LEVELS[0], 'draws': 2000, 'thin': 2}
    monkeypatch.setattr(runner, 'LEVELS', {0: settings})
    problem = fixture_problem()
    assert runner.run(problem, tmp_path).outcome == 'passed'
    assert draws_per_chain(problem_dir(tmp_path, problem) / 'globals.parquet') == FOUR_CHAINS


@pytest.mark.brms
def test_a_run_out_of_time_ends_as_cap_with_its_record(tmp_path: Path) -> None:
    """Three seconds do not cover loading brms, so level 0 times out; the record is written
    before the scheduler's limit would kill the job."""
    problem = fixture_problem()
    outcome = runner.run(problem, tmp_path, cap=3)
    dir = problem_dir(tmp_path, problem)
    assert (outcome.outcome, outcome.level) == ('cap', 0)
    assert [level['outcome'] for level in record(dir)['levels']] == ['cap']
    assert files_in(dir) == ['R.log', 'run.json']


@pytest.mark.brms
def test_a_rerun_leaves_no_file_of_the_earlier_run(tmp_path: Path) -> None:
    """A run whose contract hash moved may have passed: its draws must not sit beside the
    record of a rerun that ends otherwise, here at the cap."""
    problem = fixture_problem()
    dir = problem_dir(tmp_path, problem)
    dir.mkdir()
    (dir / 'globals.parquet').write_text('an earlier run')
    runner.run(problem, tmp_path, cap=3)
    assert files_in(dir) == ['R.log', 'run.json']


@pytest.mark.brms
def test_an_r_error_ends_the_run_as_error_and_keeps_r_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An adapt_delta above 1 makes cmdstanr stop, as a broken model would: the ladder stops at
    the level that failed, since the next would fail the same way and burn the cap.
    R.log still names the R session, which run.R prints before it fits."""
    levels = {level: {**settings, 'adapt_delta': 2} for level, settings in runner.LEVELS.items()}
    monkeypatch.setattr(runner, 'LEVELS', levels)
    problem = fixture_problem()
    outcome = runner.run(problem, tmp_path)
    dir = problem_dir(tmp_path, problem)
    assert (outcome.outcome, outcome.level) == ('error', 0)
    assert [level['outcome'] for level in record(dir)['levels']] == ['error']
    assert files_in(dir) == ['R.log', 'run.json']
    log = (dir / 'R.log').read_text()
    assert 'brms_2.23.0' in log
    assert 'adapt_delta' in log


# ==============================================================================================
# every model shape
# ==============================================================================================


@pytest.mark.brms
@pytest.mark.parametrize(
    'shape', [partial(gaussian_slopes, correlated=False), binomial_trials, ordinal_problem]
)
def test_each_model_shape_writes_its_draws_stan_program_and_data(shape, tmp_path: Path) -> None:
    """Uncorrelated slopes, a binomial with trials and an ordinal model: every factor has
    at most 1,000 groups, so the random effects are kept in full and no summary is written.
    brms names the parameters of `(x1 + x2 + x3 || g1)` as the contract does, with no `cor`."""
    problem = shape()
    outcome = runner.run(problem, tmp_path)
    dir = problem_dir(tmp_path, problem)
    assert outcome.outcome == 'passed'
    assert files_in(dir) == [
        'R.log',
        'globals.parquet',
        'locals.parquet',
        'model.stan',
        'run.json',
        'standata.json',
    ]
    local = [name for names in problem.local_draws().values() for name in names]
    effects = pd.read_parquet(dir / 'locals.parquet')
    assert list(effects.columns) == ['chain', 'draw', *local]
    assert len(effects) == 4000
    assert list(pd.read_parquet(dir / 'globals.parquet').columns)[2:] == [*problem.global_draws()]
    assert (dir / 'model.stan').read_text().startswith('// generated with brms 2.23.0')
    assert json.loads((dir / 'standata.json').read_text())['N'] == len(problem.table)


@pytest.mark.brms
def test_a_summarized_factor_reaches_locals_summary_and_stays_out_of_draws_rds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the threshold lowered to 10 groups, `block`'s 6 groups keep their draws and
    `block:plot`'s 18 are summarized. `draws.rds` holds no draw of a summarized factor, which
    would run to gigabytes at tens of thousands of groups. run.R runs on its own here, so the
    test reads its raw file."""
    monkeypatch.setattr(Handoff, 'FULL_GROUPS', 10)
    handoff = Handoff(nested_problem())
    handoff.write(tmp_path, tiny_levels()[0])
    run_r = Path(runner.__file__).with_name('run.R')
    fitted = subprocess.run(['Rscript', run_r, tmp_path, tmp_path], capture_output=True, text=True)
    assert fitted.returncode == 0, fitted.stderr
    raw = pyreadr.read_r(tmp_path / 'draws.rds')[None]
    files = handoff.read(tmp_path)
    assert [column for column in raw.columns if column.startswith('r_g2[')] == []
    assert list(files['locals'].columns) == ['chain', 'draw', *[f'r[block][{j}]' for j in range(6)]]
    summary = files['locals_summary']
    assert list(summary.columns) == ['name', 'mean', 'sd', 'q5', 'q25', 'q50', 'q75', 'q95']
    assert summary['name'].tolist() == [f'r[block:plot][{j}]' for j in range(18)]


# ==============================================================================================
# a fit to one fold of a regime
# ==============================================================================================

UNSEEN = Fit('reveal', 1)  # level 0: the batch's groups unseen
SHOWN = Fit('reveal', 1, level=2, replication=0)  # two own rows of each group shown


def fold_dir(dir: Path, problem: Problem, fit: Fit) -> Path:
    return problem_dir(dir, problem) / f'{fit.regime}-{fit.fold}'


def fit_dir(dir: Path, problem: Problem, fit: Fit) -> Path:
    return fold_dir(dir, problem, fit) / f'{fit.level}-{fit.replication}'


def program_files(dir: Path, problem: Problem, fit: Fit) -> dict[str, int]:
    """Each file of the fold's compiled program, with the time it was last written."""
    program = fold_dir(dir, problem, fit) / 'program'
    return {path.name: path.stat().st_mtime_ns for path in program.iterdir()}


def column_names(index: pd.Index) -> list[str]:
    return [str(row) for row in index]


@pytest.fixture(scope='module')
def fitted(tmp_path_factory: pytest.TempPathFactory) -> tuple[Problem, Path, dict, dict]:
    """Two fits of one fold, shared by the tests that read a passing fit,
    with the fold's program as each left it."""
    problem = fixture_problem()
    dir = tmp_path_factory.mktemp('fits')
    outcomes = {}
    programs = {}
    for fit in (UNSEEN, SHOWN):
        outcomes[fit] = runner.run(problem, dir, fit, cap=600)
        programs[fit] = program_files(dir, problem, fit)
    return problem, dir, outcomes, programs


@pytest.mark.brms
def test_a_passing_fit_keeps_4000_draws_of_each_predicted_row_and_no_parameter(fitted) -> None:
    """Above level 0, a fit predicts the test rows of its batch, a column each, named by the row's
    index in the problem's table."""
    problem, dir, outcomes, _ = fitted
    held = problem.held('reveal', 1)
    test = held.index[problem.table.loc[held.index, 'test']]
    files = fit_dir(dir, problem, SHOWN)
    draws = pd.read_parquet(files / 'predictions.parquet')
    assert outcomes[SHOWN].outcome == 'passed'
    assert files_in(files) == ['R.log', 'predictions.parquet', 'run.json']
    assert list(draws.columns) == ['chain', 'draw', *column_names(test)]
    assert draws_per_chain(files / 'predictions.parquet') == FOUR_CHAINS
    assert (draws.dtypes.iloc[2:] == 'float64').all()


@pytest.mark.brms
def test_a_fit_records_its_name_and_cap_beside_the_tasks_seed(fitted) -> None:
    problem, dir, _, _ = fitted
    written = record(fit_dir(dir, problem, SHOWN))
    assert written['fit'] == {'regime': 'reveal', 'fold': 1, 'level': 2, 'replication': 0}
    assert written['cap'] == 600
    assert written['seed'] == 75704431


@pytest.mark.brms
def test_a_group_the_fit_never_saw_is_predicted_from_the_population(fitted) -> None:
    """At level 0 no group of the batch is seen, so each draw takes its effect from the population,
    centered on 0. The posterior predictive mean of a row then sits on its fixed effects, which
    least squares over the seen rows gives, as for the reference's intercept, within Monte Carlo
    error. A column under another row's name would miss it."""
    problem, dir, _, _ = fitted
    seen = problem.standardized('reveal', 1)
    held = problem.held('reveal', 1)
    design = ['Intercept', 'x', 'sex']
    fixed = np.linalg.lstsq(seen[design].to_numpy(), seen['y'].to_numpy(), rcond=None)[0]
    expected = held[design].to_numpy() @ fixed  # (n,)
    draws = pd.read_parquet(fit_dir(dir, problem, UNSEEN) / 'predictions.parquet')
    predicted = draws[column_names(held.index)]
    tolerance = 4 * predicted.std() / np.sqrt(400)
    assert (abs(predicted.mean() - expected) < tolerance).all()


@pytest.mark.brms
def test_a_second_fit_of_a_fold_reuses_its_compiled_program(fitted) -> None:
    """A compile takes longer than a small fit, and every fit of a fold runs one program."""
    _, _, _, programs = fitted
    assert programs[UNSEEN]
    assert programs[SHOWN] == programs[UNSEEN]


@pytest.mark.brms
def test_a_fit_out_of_time_ends_as_cap_with_its_record(tmp_path: Path) -> None:
    problem = fixture_problem()
    outcome = runner.run(problem, tmp_path, SHOWN, cap=3)
    files = fit_dir(tmp_path, problem, SHOWN)
    assert (outcome.outcome, outcome.level) == ('cap', 0)
    assert files_in(files) == ['R.log', 'run.json']
