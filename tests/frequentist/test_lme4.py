"""The fitter's seam: a table, a formula and a family in, lme4's fit read back."""

from __future__ import annotations

import json
import math
import subprocess
from dataclasses import dataclass

import numpy as np
import pandas as pd
import pytest
from mixedbench.frequentist import Fit, build_design, fit, lme4

from ..conftest import nested

TIMEOUT = 60  # seconds, far above what these fits take


def balanced_one_way() -> pd.DataFrame:
    """Six groups of five rows, the groups spread well beyond the rows within them."""
    rng = np.random.default_rng(1)
    g = np.repeat([f'g{j}' for j in range(6)], 5)
    y = rng.normal(0, 1.5, 6).repeat(5) + rng.normal(10, 1, 30)
    return pd.DataFrame({'g': g, 'y': y})


def flat_groups() -> pd.DataFrame:
    """Six groups of the same five responses, so the groups spread by nothing: τ² is 0.
    `z` is negative beside each group's mean, so a log drops those rows and leaves the means."""
    g = np.repeat([f'g{j}' for j in range(6)], 5)
    y = np.tile([8.0, 9.0, 10.0, 11.0, 12.0], 6)
    z = np.tile([1.0, 2.0, -1.0, 3.0, 4.0], 6)
    return pd.DataFrame({'g': g, 'y': y, 'z': z})


def crossed_large() -> pd.DataFrame:
    """20,000 rows over two crossed factors of 2,000 and 500 groups, a slope on the first:
    seconds of lme4's work."""
    rng = np.random.default_rng(2)
    n = 20_000
    g = rng.integers(0, 2000, n)
    h = rng.integers(0, 500, n)
    x = rng.normal(0, 1, n)
    y = x + rng.normal(0, 1, 2000)[g] * (1 + x) + rng.normal(0, 1, 500)[h] + rng.normal(0, 1, n)
    return pd.DataFrame({'g': g, 'h': h, 'x': x, 'y': y})


def logistic(eta: np.ndarray) -> np.ndarray:
    return 1 / (1 + np.exp(-eta))


def generalized(family: str) -> pd.DataFrame:
    """Ten groups of 20 rows, a covariate and a group intercept on the link scale."""
    rng = np.random.default_rng(3)
    g = np.repeat(np.arange(10), 20)
    x = rng.normal(0, 1, len(g))
    eta = -0.3 + 0.8 * x + rng.normal(0, 0.7, 10)[g]
    if family == 'bernoulli':
        y = rng.binomial(1, logistic(eta))
    else:
        y = rng.poisson(np.exp(eta))
    return pd.DataFrame({'g': [f'g{j}' for j in g], 'x': x, 'y': y})


def simulated(family: str) -> pd.DataFrame:
    """600 rows over two crossed factors of 20 and 10 groups, an intercept and a slope of `x` per
    `g` drawn apart, so that no variance or correlation lies at its bound."""
    rng = np.random.default_rng(5)
    n = 600
    g = rng.integers(0, 20, n)
    h = rng.integers(0, 10, n)
    x = rng.normal(0, 1, n)
    u = rng.normal(0, 0.7, (20, 2))[g]  # (n, 2)
    eta = 0.2 + 0.6 * x + u[:, 0] + u[:, 1] * x + rng.normal(0, 0.6, 10)[h]
    if family == 'gaussian':
        y = eta + rng.normal(0, 1, n)
    elif family == 'bernoulli':
        y = rng.binomial(1, logistic(eta))
    else:
        y = rng.poisson(np.exp(eta))
    return pd.DataFrame({'g': [f'g{j}' for j in g], 'h': [f'h{j}' for j in h], 'x': x, 'y': y})


def run_r(dir, *statements: str) -> str:
    """What R statements print, run on the table `fit` wrote to `dir`, read as `table`."""
    script = '\n'.join([
        'args <- commandArgs(trailingOnly = TRUE)',
        'table <- read.csv(file.path(args[[1]], "table.csv"))',
        *statements,
    ])  # fmt: skip
    process = subprocess.run(
        ['Rscript', '-e', script, dir], capture_output=True, text=True, check=True
    )
    return process.stdout


def insight_distribution_variance(dir, formula: str, r_family: str) -> float:
    """insight's distribution variance of the same model, fitted to the table `fit` wrote."""
    printed = run_r(
        dir,
        f'model <- lme4::glmer({formula}, data = table, family = {r_family})',
        'cat(insight::get_variance_distribution(model))',
    )
    return float(printed)


def nakagawa(dir, formula: str, family: str) -> tuple[float, float]:
    """performance's marginal and conditional R² of the same model, fitted to the table `fit`
    wrote."""
    fitter = {
        'gaussian': 'lme4::lmer({})',
        'bernoulli': 'lme4::glmer({}, family = binomial)',
        'poisson': 'lme4::glmer({}, family = poisson)',
    }[family].format(f'{formula}, data = table')
    printed = run_r(
        dir,
        f'model <- {fitter}',
        'r2 <- performance::r2_nakagawa(model)',
        'cat(r2$R2_marginal, r2$R2_conditional)',
    )
    marginal, conditional = printed.split()
    return float(marginal), float(conditional)


@dataclass(frozen=True)
class OneWay:
    """REML of a balanced one-way design in closed form (Searle, Casella and McCulloch 1992,
    chapter 3): σ²_ε is the within mean square MSW, τ² = (MSB − MSW) / n, and the intercept is the
    grand mean with variance MSB / (m n).
    A group's conditional mode is its deviation from the grand mean, shrunk by τ² / (τ² + MSW / n),
    and its conditional variance that share of MSW / n."""

    m: int
    n: int
    grand: float
    means: pd.Series  # per group
    msw: float
    msb: float

    @property
    def tau2(self) -> float:
        return (self.msb - self.msw) / self.n

    @property
    def shrinkage(self) -> float:
        return self.tau2 / (self.tau2 + self.msw / self.n)

    @property
    def modes(self) -> pd.Series:
        return self.shrinkage * (self.means - self.grand)

    @property
    def mode_sd(self) -> float:
        return math.sqrt(self.shrinkage * self.msw / self.n)


def solve_one_way(table: pd.DataFrame) -> OneWay:
    sizes = table.groupby('g').size()
    m = len(sizes)
    n = int(sizes.iloc[0])
    means = table.groupby('g')['y'].mean()
    grand = table['y'].mean()
    msw = ((table['y'] - table['g'].map(means)) ** 2).sum() / (m * (n - 1))
    msb = n * ((means - grand) ** 2).sum() / (m - 1)
    return OneWay(m, n, grand, means, msw, msb)


@pytest.mark.lme4
def test_a_balanced_one_way_design_returns_the_closed_form_reml_estimates(tmp_path):
    """The random variance is τ², a constant predictor carries no fixed variance, and η adds each
    group's conditional mode to the grand mean."""
    table = balanced_one_way()
    reml = solve_one_way(table)
    eta = reml.grand + table['g'].map(reml.modes)
    intercept = (reml.grand, np.sqrt(reml.msb / (reml.m * reml.n)))

    fitted = fit(table, 'y ~ 1 + (1 | g)', 'gaussian', tmp_path, TIMEOUT)

    assert (fitted.status, fitted.message, fitted.n_obs) == ('ok', '', reml.m * reml.n)
    assert fitted.fixed == {'(Intercept)': pytest.approx(intercept, rel=1e-4)}
    [term] = fitted.terms
    assert (term.factor, term.columns, term.correlations) == ('g', ('(Intercept)',), ((1.0,),))
    assert term.variances == pytest.approx((reml.tau2,), rel=1e-4)
    assert fitted.variances == pytest.approx({'g': reml.tau2}, rel=1e-4)
    assert fitted.sigma == pytest.approx(np.sqrt(reml.msw), rel=1e-4)
    assert fitted.sigma2_fixed == pytest.approx(0, abs=1e-12)
    assert fitted.sd_eta == pytest.approx(eta.std(), rel=1e-4)
    assert fitted.max_abs_eta == pytest.approx(eta.abs().max(), rel=1e-4)
    assert fitted.sigma2_distribution == 0


@pytest.mark.lme4
def test_the_linear_predictor_adds_the_offset(tmp_path):
    """sd(η̂) and max |η̂| read η̂ with the offset, as lme4 predicts on the link scale.
    Flat groups leave no group spread, so η̂ is their mean 10 plus the offset, -15 at its largest."""
    offset = np.linspace(-25, 0, 30)
    flat = flat_groups()
    table = flat.assign(o=offset, y=flat['y'] + offset)

    fitted = fit(table, 'y ~ 1 + offset(o) + (1 | g)', 'gaussian', tmp_path, TIMEOUT)

    assert fitted.status == 'singular'
    assert fitted.max_abs_eta == pytest.approx(15)
    assert fitted.sd_eta == pytest.approx(np.std(offset, ddof=1))


@pytest.mark.lme4
@pytest.mark.parametrize(
    ('ordered', 'names'),
    [
        pytest.param(False, ['(Intercept)', 'xa', 'xb'], id='a factor contrasts its first level'),
        pytest.param(True, ['(Intercept)', 'x.L', 'x.Q'], id='an ordered one its polynomials'),
    ],
)
def test_a_categorical_column_reaches_lme4_with_its_levels_in_order(tmp_path, ordered, names):
    """R would sort `c`, `a`, `b` itself and take `a` as the reference."""
    table = balanced_one_way()
    levels = pd.CategoricalDtype(['c', 'a', 'b'], ordered=ordered)
    categorical = table.assign(x=pd.Series(['a', 'b', 'c'] * 10).astype(levels))

    fitted = fit(categorical, 'y ~ x + (1 | g)', 'gaussian', tmp_path, TIMEOUT)

    assert list(fitted.fixed) == names


@pytest.mark.lme4
@pytest.mark.parametrize(
    ('table', 'formula', 'timeout', 'status', 'message', 'estimated'),
    [
        pytest.param(flat_groups, 'y ~ 1 + (1 | g)', TIMEOUT, 'singular', '', True, id='a variance at its bound is singular, lme4\'s note muffled'),
        pytest.param(flat_groups, 'y ~ log(z) + (1 | g)', TIMEOUT, 'warning', 'NaNs produced', True, id='a warning outranks the singular fit it comes with'),
        pytest.param(flat_groups, 'y ~ s(z) + (1 | g)', TIMEOUT, 'error', 'could not find function "s"', False, id='a formula lme4 refuses is an error with its message'),
        pytest.param(crossed_large, 'y ~ x + (x | g) + (1 | h)', 0.1, 'timeout', 'reached elapsed time limit', False, id='a fit stopped at its limit is a timeout'),
    ],
)  # fmt: skip
def test_a_fit_ends_with_the_worst_status_that_applies_and_its_message(
    tmp_path, table, formula, timeout, status, message, estimated
):
    fitted = fit(table(), formula, 'gaussian', tmp_path, timeout)

    assert (fitted.status, fitted.message) == (status, message)
    assert (fitted.seconds >= timeout) == (status == 'timeout')
    assert (fitted.n_obs is not None) == estimated
    assert bool(fitted.fixed) == estimated
    assert (fitted.sd_eta is not None) == estimated
    assert (fitted.max_abs_eta is not None) == estimated


def test_a_formula_without_a_random_term_is_recorded_without_a_fit(tmp_path):
    """A model documented in words names no grouping factor, so R never runs."""
    fitted = fit(balanced_one_way(), 'y ~ a nonlinear model in time', 'gaussian', tmp_path, TIMEOUT)

    assert fitted == Fit('no_formula')
    assert list(tmp_path.iterdir()) == []


@pytest.mark.lme4
@pytest.mark.parametrize(
    ('family', 'r_family'),
    [
        pytest.param('bernoulli', 'binomial', id='bernoulli: the logistic variance'),
        pytest.param('poisson', 'poisson', id='poisson: ln(1 + 1/lambda) of the null model'),
    ],
)
def test_a_generalized_fit_has_no_residual_sd_and_adds_the_family_variance(
    tmp_path, family, r_family
):
    """Nakagawa, Johnson and Schielzeth (2017): π²/3 for the logit,
    ln(1 + 1/λ) for the log with λ the mean count of the model with an intercept and the same
    random effects."""
    formula = 'y ~ x + (1 | g)'

    fitted = fit(generalized(family), formula, family, tmp_path, TIMEOUT)

    assert (fitted.status, fitted.sigma) == ('ok', None)
    expected = insight_distribution_variance(tmp_path, formula, r_family)
    assert fitted.sigma2_distribution == pytest.approx(expected, rel=1e-6)


@pytest.mark.lme4
def test_the_null_model_of_a_poisson_fit_reports_its_warnings_apart(tmp_path):
    """The distribution variance of a Poisson fit comes from a second fit, the null model, whose
    warnings join the message prefixed and leave its value in place. A count of 2.5 warns in both
    fits, and the fit also warns of its Hessian."""
    table = generalized('poisson').astype({'y': float})
    table.loc[0, 'y'] = 2.5

    fitted = fit(table, 'y ~ x + (1 | g)', 'poisson', tmp_path, TIMEOUT)

    warned = 'non-integer x = 2.500000'
    messages = fitted.message.split('; ')  # the fit's own warnings first, the null model's last
    assert (messages[0], messages[-1]) == (warned, f'null model: {warned}')
    assert fitted.sigma2_distribution is not None


@pytest.mark.lme4
@pytest.mark.parametrize(
    ('family', 'formula'),
    [
        pytest.param('gaussian', 'y ~ x + (1 + x | g) + (1 | h)', id='gaussian with a correlated slope'),
        pytest.param('bernoulli', 'y ~ x + (1 | g) + (1 | h)', id='bernoulli over two crossed factors'),
        pytest.param('poisson', 'y ~ x + (1 + x | g) + (1 | h)', id='poisson with a correlated slope'),
    ],
)  # fmt: skip
def test_r2_matches_performance_on_the_same_fit(tmp_path, family, formula):
    """performance (Lüdecke et al. 2021) computes Nakagawa's R² apart from this package.
    An uncorrelated slope `(1 + x || g)` is no case: insight 1.5.2 keeps only the first of a
    factor's terms, here the intercept, in the fit's and the null model's random variance."""
    fitted = fit(simulated(family), formula, family, tmp_path, TIMEOUT)

    assert fitted.status == 'ok'
    expected = nakagawa(tmp_path, formula, family)
    assert (fitted.r2_marginal, fitted.r2_conditional) == pytest.approx(expected, abs=1e-4)


@pytest.mark.lme4
def test_a_model_without_fixed_effects_has_none_and_no_fixed_variance(tmp_path):
    """`y ~ 0 + (1 | g)` leaves the mean to the groups, as rethinking's Prussian horse kicks do."""
    fitted = fit(balanced_one_way(), 'y ~ 0 + (1 | g)', 'gaussian', tmp_path, TIMEOUT)

    assert (fitted.status, fitted.fixed, fitted.sigma2_fixed) == ('ok', {}, 0)


@pytest.mark.lme4
def test_a_binary_response_of_text_fits_as_its_0_1_coding(tmp_path):
    """A source may store a binary response as `N` and `Y`, which glmer takes only as a factor."""
    coded = generalized('bernoulli')
    text = coded.assign(y=coded['y'].map({0: 'N', 1: 'Y'}))

    expected = fit(coded, 'y ~ x + (1 | g)', 'bernoulli', tmp_path / 'coded', TIMEOUT)
    fitted = fit(text, 'y ~ x + (1 | g)', 'bernoulli', tmp_path / 'text', TIMEOUT)

    assert fitted.status == 'ok'
    assert fitted.fixed['x'] == pytest.approx(expected.fixed['x'], rel=1e-9)
    assert fitted.variances == pytest.approx(expected.variances, rel=1e-9)


@pytest.mark.lme4
def test_text_columns_of_different_values_compare_in_the_formula(tmp_path):
    """olympics' same-country indicator `I(pcountry == jcountry)`:
    as factors of different levels, R refuses to compare them."""
    table = balanced_one_way()
    table['a'] = ['x', 'y', 'z'] * 10
    table['b'] = ['x', 'w'] * 15

    fitted = fit(table, 'y ~ I(a == b) + (1 | g)', 'gaussian', tmp_path, TIMEOUT)

    assert (fitted.status, list(fitted.fixed)) == ('ok', ['(Intercept)', 'I(a == b)TRUE'])


@pytest.mark.lme4
def test_a_fit_by_another_lme4_than_the_pin_raises(tmp_path, monkeypatch):
    """A pass mixing lme4 versions would mix their optimizers' estimates."""
    monkeypatch.setattr(lme4, 'LME4', '0.0.0')

    with pytest.raises(RuntimeError, match='differs from the pin 0.0.0'):
        fit(balanced_one_way(), 'y ~ 1 + (1 | g)', 'gaussian', tmp_path, TIMEOUT)


@pytest.mark.lme4
def test_a_factor_of_several_terms_carries_the_variance_of_each(tmp_path):
    """`(1 + x || g)` is two terms of `g`, so z'Σz has no covariance:
    its mean over rows is τ₀² + τ₁² mean(x²) (Johnson 2014)."""
    rng = np.random.default_rng(4)
    g = np.repeat(np.arange(10), 20)
    x = rng.normal(0, 1, len(g))
    u = rng.normal(0, 1, (10, 2))[g]  # (n, 2)
    y = 1 + x + u[:, 0] + u[:, 1] * x + rng.normal(0, 0.5, len(g))
    table = pd.DataFrame({'g': [f'g{j}' for j in g], 'x': x, 'y': y})

    fitted = fit(table, 'y ~ x + (1 + x || g)', 'gaussian', tmp_path, TIMEOUT)

    assert fitted.status == 'ok'
    intercept, slope = fitted.terms
    assert (intercept.factor, slope.factor, slope.columns) == ('g', 'g', ('x',))
    expected = intercept.variances[0] + slope.variances[0] * (table['x'] ** 2).mean()
    assert fitted.variances == pytest.approx({'g': expected}, rel=1e-9)


@pytest.mark.lme4
def test_each_factor_carries_its_own_terms_whatever_order_lme4_fits_them_in(tmp_path):
    """lme4 fits the factor of more levels first, here `site:plot` before `site`,
    and its integer columns compose by level, not as R's sequence `site:plot`.
    The slope term stays with `site`: τ₀² + 2 τ₀₁ mean(x) + τ₁² mean(x²) (Johnson 2014)."""
    rng = np.random.default_rng(5)
    site = np.repeat(np.arange(5), 40)
    plot = np.tile(np.repeat(np.arange(4), 10), 5)  # 0 to 3 within each site
    x = rng.normal(1, 1, len(site))
    u = rng.normal(0, 1, (5, 2))[site]  # (n, 2)
    v = rng.normal(0, 0.7, 20)[site * 4 + plot]
    y = 1 + x + u[:, 0] + u[:, 1] * x + v + rng.normal(0, 0.5, len(site))
    table = pd.DataFrame({'site': site, 'plot': plot, 'x': x, 'y': y})

    fitted = fit(table, 'y ~ x + (1 + x | site) + (1 | site:plot)', 'gaussian', tmp_path, TIMEOUT)

    assert (fitted.status, fitted.message) == ('ok', '')
    composite, slopes = fitted.terms
    assert (composite.factor, slopes.factor) == ('site:plot', 'site')
    tau0, tau1 = slopes.variances
    tau01 = slopes.correlations[0][1] * np.sqrt(tau0 * tau1)
    expected = tau0 + 2 * tau01 * table['x'].mean() + tau1 * (table['x'] ** 2).mean()
    assert fitted.variances == pytest.approx(
        {'site:plot': composite.variances[0], 'site': expected}, rel=1e-9
    )


@pytest.mark.lme4
def test_a_message_is_one_line(tmp_path):
    """R's parse error points at the formula over three lines; fits.csv keeps a cell per line."""
    formula = 'y ~ 1 + (1 | g), a note'

    fitted = fit(balanced_one_way(), formula, 'gaussian', tmp_path, TIMEOUT)

    assert fitted.message == "<text>:1:16: unexpected ',' 1: y ~ 1 + (1 | g), ^"


# ==============================================================================================
# the predicted rows
# ==============================================================================================


def split(table: pd.DataFrame, group: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The rows of every group but `group`, which a fit sees, and the rows it predicts with a blank
    response: `group`'s, which it never sees, and the table's first two, which it sees."""
    unseen = table['g'] == group
    predicted = pd.concat([table[unseen], table[:2]]).assign(y=np.nan)
    return table[~unseen], predicted


def fixed_part(fitted: Fit, x: pd.Series) -> pd.Series:
    """Xβ̂ of a fit of `y ~ x + ...` at the covariate `x`."""
    return fitted.fixed['(Intercept)'][0] + fitted.fixed['x'][0] * x


@pytest.mark.lme4
def test_a_fit_predicts_each_row_with_zero_effect_for_a_group_it_never_saw(tmp_path):
    """A seen group's linear predictor adds its conditional mode to the grand mean, an unseen
    group's adds 0. The identity link makes the mean the linear predictor."""
    seen, predicted = split(balanced_one_way(), 'g5')
    reml = solve_one_way(seen)
    modes = reml.modes.reindex(predicted['g'], fill_value=0.0).to_numpy()
    eta = reml.grand + modes
    expected = pd.DataFrame({'eta': eta, 'mu': eta}, index=predicted.index)

    fitted = fit(seen, 'y ~ 1 + (1 | g)', 'gaussian', tmp_path, TIMEOUT, predicted)

    pd.testing.assert_frame_equal(fitted.predictions, expected, rtol=1e-4)


@pytest.mark.lme4
def test_a_fit_returns_each_predicted_groups_conditional_mode_and_sd(tmp_path):
    """A seen group's mode and sd follow the closed form. An unseen group's are 0 and τ, since the
    fit draws it from the population. The groups come in the order the predicted rows name them."""
    seen, predicted = split(balanced_one_way(), 'g5')
    reml = solve_one_way(seen)
    expected = pd.DataFrame({
        'factor': ['g', 'g'],
        'group': ['g5', 'g0'],
        'column': ['(Intercept)', '(Intercept)'],
        'mode': [0.0, reml.modes['g0']],
        'sd': [math.sqrt(reml.tau2), reml.mode_sd],
    })  # fmt: skip

    fitted = fit(seen, 'y ~ 1 + (1 | g)', 'gaussian', tmp_path, TIMEOUT, predicted)

    pd.testing.assert_frame_equal(fitted.modes, expected, rtol=1e-4)


@pytest.mark.lme4
def test_a_fold_of_unseen_groups_is_predicted_by_the_fixed_part_and_the_population(tmp_path):
    """A fit that never saw a group predicts it by Xβ̂ and gives each column of its terms a mode of 0
    and the column's sd. `||` splits the slope into a term of its own."""
    table = simulated('gaussian')
    unseen = table['g'].isin(['g18', 'g19'])
    predicted = table[unseen].assign(y=np.nan)
    groups = list(predicted['g'].unique())

    fitted = fit(table[~unseen], 'y ~ x + (x || g)', 'gaussian', tmp_path, TIMEOUT, predicted)

    eta = fixed_part(fitted, predicted['x'])
    expected = pd.DataFrame({'eta': eta, 'mu': eta})
    pd.testing.assert_frame_equal(fitted.predictions, expected, rtol=1e-9)
    [(variance,), (slope_variance,)] = [term.variances for term in fitted.terms]
    modes = pd.DataFrame({
        'factor': 'g',
        'group': groups * 2,
        'column': ['(Intercept)'] * 2 + ['x'] * 2,
        'mode': 0.0,
        'sd': [math.sqrt(variance)] * 2 + [math.sqrt(slope_variance)] * 2,
    })  # fmt: skip
    pd.testing.assert_frame_equal(fitted.modes, modes, rtol=1e-9)


@pytest.mark.lme4
@pytest.mark.parametrize(
    ('family', 'mean'),
    [
        pytest.param('bernoulli', logistic, id='bernoulli: the logistic'),
        pytest.param('poisson', np.exp, id='poisson: the exponential'),
    ],
)
def test_a_generalized_fit_predicts_the_mean_by_the_inverse_link(tmp_path, family, mean):
    """The unseen group g9 sits at Xβ̂ on the link scale."""
    seen, predicted = split(generalized(family), 'g9')

    fitted = fit(seen, 'y ~ x + (1 | g)', family, tmp_path, TIMEOUT, predicted)

    predictions = fitted.predictions
    unseen = predicted['g'] == 'g9'
    eta = fixed_part(fitted, predicted.loc[unseen, 'x'])
    assert predictions.loc[unseen, 'eta'].to_numpy() == pytest.approx(eta.to_numpy(), rel=1e-9)
    assert predictions['mu'].to_numpy() == pytest.approx(mean(predictions['eta']), rel=1e-9)


@pytest.mark.lme4
def test_a_fit_without_predicted_rows_writes_output_json_as_pipeline_fits_reads_it(tmp_path):
    """pipeline/fits.py reads output.json, which the predicted rows leave as it was."""
    fitted = fit(balanced_one_way(), 'y ~ 1 + (1 | g)', 'gaussian', tmp_path, TIMEOUT)

    output = json.loads((tmp_path / 'output.json').read_text())
    assert list(output) == [
        'status', 'seconds', 'message', 'n_obs', 'fixed', 'terms', 'sigma', 'variances',
        'sigma2_fixed', 'sd_eta', 'max_abs_eta', 'sigma2_distribution', 'lme4',
    ]  # fmt: skip
    assert (fitted.predictions, fitted.modes) == (None, None)


@pytest.mark.lme4
def test_a_fit_that_ends_without_estimates_predicts_no_row(tmp_path):
    table = flat_groups()

    fitted = fit(table, 'y ~ s(z) + (1 | g)', 'gaussian', tmp_path, TIMEOUT, table[:3])

    assert (fitted.status, fitted.predictions, fitted.modes) == ('error', None, None)


# ==============================================================================================
# the variance partition
# ==============================================================================================


@pytest.mark.parametrize(
    'fitted, residual, r2, icc, icc_adjusted',
    [
        pytest.param(
            nested(), 1.0, (2 / 7, 5 / 7), (1 / 7, 2 / 7), (0.2, 0.4),
            id='gaussian: a residual of 1, a total of 3.5',
        ),
        pytest.param(
            nested(sigma=None, sigma2_distribution=3.2898681337),
            None, (0.1727155, 0.4317888), (0.08635775, 0.1727155), (0.1043870, 0.2087740),
            id='bernoulli: no residual, the logistic pi^2/3, a total of 5.79',
        ),
    ],
)  # fmt: skip
def test_a_fit_shares_its_variance_between_fixed_part_factors_and_residual(
    fitted: Fit, residual: float | None, r2: tuple, icc: tuple, icc_adjusted: tuple
) -> None:
    """Nakagawa, Johnson and Schielzeth (2017): R² over σ²_f + Σ σ²_g + σ²_ε + σ²_d, a factor's
    ICC its σ²_g over the same total, its adjusted ICC over the total without σ²_f.
    fits.csv and tabdgp's refits read the partition off the fit."""
    factors = ('herd:region', 'region')
    assert fitted.sigma2_random == 1.5
    assert fitted.sigma2_residual == residual
    assert (fitted.r2_marginal, fitted.r2_conditional) == pytest.approx(r2)
    assert fitted.icc == pytest.approx(dict(zip(factors, icc)))
    assert fitted.icc_adjusted == pytest.approx(dict(zip(factors, icc_adjusted)))


def test_a_fit_without_estimates_has_no_partition() -> None:
    unfitted = Fit('error', 0.2, 'could not find function "s"')
    partition = (
        unfitted.sigma2_random,
        unfitted.sigma2_residual,
        unfitted.r2_marginal,
        unfitted.r2_conditional,
        unfitted.icc,
        unfitted.icc_adjusted,
    )
    assert partition == (None, None, None, None, {}, {})


def test_a_fit_without_a_distribution_variance_has_no_share_of_a_total() -> None:
    """A Poisson fit whose null model failed keeps its components, but the total of R² and ICC
    lacks σ²_d."""
    fitted = nested(sigma=None, sigma2_distribution=None)

    shares = (fitted.r2_marginal, fitted.r2_conditional, fitted.icc, fitted.icc_adjusted)

    assert (fitted.sigma2_fixed, fitted.sigma2_random) == (1.0, 1.5)
    assert shares == (None, None, {}, {})


# ==============================================================================================
# lme4's design
# ==============================================================================================


def design_table() -> pd.DataFrame:
    """Ten rows: `x` missing on row 2, `diet` of levels c < a < b, an offset `o`,
    `g` of three groups and `h` of two."""
    return pd.DataFrame(
        {
            'g': ['g1'] * 3 + ['g2'] * 3 + ['g3'] * 4,
            'h': ['h1', 'h2'] * 5,
            'x': [0.5, 1.0, np.nan, 2.0, -1.0, 0.0, 1.5, 3.0, -0.5, 2.5],
            'diet': pd.Categorical(list('abcabcabca'), categories=['c', 'a', 'b']),
            'o': [0.1 * i for i in range(10)],
            'y': [1.2, 0.4, 2.2, 3.1, -0.7, 0.9, 2.4, 4.0, 0.3, 3.3],
        }
    )


@pytest.mark.lme4
def test_the_design_holds_the_kept_rows_x_the_offset_and_each_factors_z_in_lme4s_order() -> None:
    """tabdgp draws responses on the registry's designs as lme4 builds them (tabdgp#77).
    lme4 drops row 2, codes `diet` against its first level c, and orders the factors by their
    levels, `g` before `h`. `(1 + x || g)` is two terms of `g`, whose columns stand side by side
    in lme4's order, the slope's first."""
    formula = 'y ~ x + diet + offset(o) + (1 | h) + (1 + x || g)'
    kept = [0, 1, 3, 4, 5, 6, 7, 8, 9]
    x = [0.5, 1.0, 2.0, -1.0, 0.0, 1.5, 3.0, -0.5, 2.5]
    a = [1, 0, 1, 0, 0, 1, 0, 0, 1]
    b = [0, 1, 0, 1, 0, 0, 1, 0, 0]

    built = build_design(design_table(), formula, 'gaussian')

    assert built.rows.tolist() == kept
    assert built.y.tolist() == [1.2, 0.4, 3.1, -0.7, 0.9, 2.4, 4.0, 0.3, 3.3]
    assert built.columns == ('(Intercept)', 'x', 'dieta', 'dietb')
    assert built.X.tolist() == [list(row) for row in zip([1] * 9, x, a, b)]
    assert built.offset == pytest.approx([0.1 * i for i in kept])
    g, h = built.factors
    assert (g.name, g.terms, g.levels) == ('g', (('x',), ('(Intercept)',)), ('g1', 'g2', 'g3'))
    assert g.Z.tolist() == [[value, 1] for value in x]
    assert g.codes.tolist() == [0, 0, 1, 1, 1, 2, 2, 2, 2]
    assert (h.name, h.terms, h.levels) == ('h', (('(Intercept)',),), ('h1', 'h2'))
    assert h.Z.tolist() == [[1]] * 9
    assert h.codes.tolist() == [0, 1, 1, 0, 1, 0, 1, 0, 1]


@pytest.mark.lme4
def test_the_design_of_a_model_without_fixed_effects_has_an_x_without_columns() -> None:
    """lme4's X of `y ~ 0 + (1 | g)` has no column names, which R once refused to write (#207)."""
    built = build_design(design_table(), 'y ~ 0 + (1 | g)', 'gaussian')

    assert built.columns == ()
    assert built.X.shape == (10, 0)


@pytest.mark.lme4
@pytest.mark.parametrize(
    'response, y',
    [
        pytest.param(['yes', 'no'] * 5, [1, 0] * 5, id='text, its first level in sorted order 0'),
        pytest.param(
            pd.Categorical(['yes', 'no'] * 5, categories=['yes', 'no']), [0, 1] * 5,
            id='a categorical, its first level 0',
        ),
    ],
)  # fmt: skip
def test_the_design_reads_a_text_or_categorical_response_as_the_fit_does(
    response: list | pd.Categorical, y: list[int]
) -> None:
    """glmer reads a binary response's first level as 0, so tabdgp's mean of y is the fit's."""
    built = build_design(design_table().assign(y=response), 'y ~ x + (1 | g)', 'bernoulli')
    assert built.y.tolist() == [y[i] for i in built.rows]
