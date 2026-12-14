"""lme4.py defines a mixed model's frequentist fit: a table, a formula and a family in,
lme4's fit out.

Python writes the table and the model for R, and `lme4.R` fits the formula as written.
R writes back how the fit ended, the fixed effects with their Wald standard errors,
the random terms, and the variance components of Nakagawa, Johnson and Schielzeth (2017).
Given rows to predict, it also writes back their predictions and their groups' conditional modes.
`build_design` reads the same table and formula into the design lme4 fits, without fitting.

pipeline:
---------
a table, a formula and a family, and rows to predict or none
-> table.csv, predicted.csv, input.json with the levels for R   fit, _write
-> lme4's fit, its components and predictions, output.json      lme4.R fit
-> the fit, lme4 checked against its pin                         _read
or
-> lme4's design, output.json                                    lme4.R design
-> the design, lme4 checked against its pin                      _read_design
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd

LME4 = '2.0.6'
TIMEOUT = 60 * 60  # seconds an lme4 fit may take
_HERE = Path(__file__).parent

Family = Literal['gaussian', 'bernoulli', 'poisson']  # the contract's names
Status = Literal['ok', 'singular', 'warning', 'timeout', 'error', 'no_formula']


@dataclass(frozen=True)
class Term:
    """One random term as lme4 splits the formula's: `(1 + x || g)` is two terms of `g`."""

    factor: str  # as lme4 names it: `herd:region` for `(1 | region/herd)`
    columns: tuple[str, ...]
    variances: tuple[float, ...]
    correlations: tuple[tuple[float, ...], ...]


@dataclass(frozen=True)
class Fit:
    """How a fit ended and what it estimated.
    The estimates and components are empty or `None` where it ended without them (`estimated`).

    - `variances`: per factor the mean over rows of z'Σz over its terms (Johnson 2014).
    - `sigma2_fixed`: the variance over rows of the fixed predictor Xβ̂.
    - `sigma2_distribution`: the variance the family adds on the link scale: 0, π²/3, or
      ln(1 + 1/λ) for the Poisson (Nakagawa, Johnson and Schielzeth 2017).
      None for a Poisson fit whose null model failed, since λ comes from it.
    - the variance partition: properties computed from these, R² and each factor's ICC over
      σ²_f + Σ σ²_g + σ²_ε + σ²_d, the adjusted ICC without σ²_f (the same authors).
    - `predictions`: per row a fit predicts, by its index, the linear predictor `eta` and the mean
      `mu`, with 0 for the effect of a group the fit never saw. None for a fit that predicts no row.
    - `modes`: per factor, column of its terms and group of the predicted rows, the group's
      conditional mode and its sd, 0 and the column's sd for a group the fit never saw.
      None for a fit that predicts no row.
    """

    status: Status
    seconds: float | None = None
    message: str = ''  # every warning or the error, joined by `; `
    n_obs: int | None = None
    fixed: dict[str, tuple[float, float]] = field(default_factory=dict)  # estimate, Wald se
    terms: tuple[Term, ...] = ()
    sigma: float | None = None  # gaussian
    variances: dict[str, float] = field(default_factory=dict)
    sigma2_fixed: float | None = None
    sd_eta: float | None = None  # over rows, of the linear predictor with the random effects
    max_abs_eta: float | None = None  # over rows, of the same linear predictor
    sigma2_distribution: float | None = None
    predictions: pd.DataFrame | None = None
    modes: pd.DataFrame | None = None

    @property
    def estimated(self) -> bool:
        """Whether the fit wrote estimates: it ended `ok`, `singular` or with a `warning`."""
        return self.status in ('ok', 'singular', 'warning')

    @property
    def q(self) -> dict[str, int]:
        """Per factor, the random effects per group: the columns of its terms."""
        columns = {}
        for term in self.terms:
            columns[term.factor] = columns.get(term.factor, 0) + len(term.columns)
        return columns

    # ---------------------------------------------------------------------------------
    # the variance partition, None or empty where the fit has no estimates;
    # its shares of the total also where the fit has no σ²_d
    # ---------------------------------------------------------------------------------

    @property
    def sigma2_random(self) -> float | None:
        if not self.estimated:
            return None
        return sum(self.variances.values())

    @property
    def sigma2_residual(self) -> float | None:
        if self.sigma is None:  # a generalized fit, or none
            return None
        return self.sigma**2

    @property
    def r2_marginal(self) -> float | None:
        if self.sigma2_distribution is None:
            return None
        return self.sigma2_fixed / self._sum_variances()

    @property
    def r2_conditional(self) -> float | None:
        if self.sigma2_distribution is None:
            return None
        return (self.sigma2_fixed + self.sigma2_random) / self._sum_variances()

    @property
    def icc(self) -> dict[str, float]:
        return self._compute_icc(adjusted=False)

    @property
    def icc_adjusted(self) -> dict[str, float]:
        return self._compute_icc(adjusted=True)

    def _compute_icc(self, adjusted: bool) -> dict[str, float]:
        if self.sigma2_distribution is None:
            return {}
        total = self._sum_variances()
        if adjusted:
            total -= self.sigma2_fixed
        return {factor: variance / total for factor, variance in self.variances.items()}

    def _sum_variances(self) -> float:
        residual = self.sigma2_residual or 0
        return self.sigma2_fixed + self.sigma2_random + residual + self.sigma2_distribution


@dataclass(frozen=True)
class Factor:
    """A grouping factor of lme4's design: its terms, its levels and each row's random columns."""

    name: str  # as lme4 names it: `herd:region` for `(1 | region/herd)`
    terms: tuple[tuple[str, ...], ...]  # each term's columns: `(1 + x || g)` is two terms of `g`
    levels: tuple[str, ...]
    Z: np.ndarray  # (n, q) its terms' columns side by side
    codes: np.ndarray  # (n,) each row's level, 0-based


@dataclass(frozen=True)
class Design:
    """The design lme4 builds from a formula before it fits, over the rows it keeps."""

    rows: np.ndarray  # (n,) their 0-based positions in the table
    y: np.ndarray  # (n,) as the fit reads it: a binary text or categorical 0 at its first level
    columns: tuple[str, ...]  # X's, as lme4 names them
    X: np.ndarray  # (n, d)
    offset: np.ndarray  # (n,) 0 without one
    factors: tuple[Factor, ...]  # in lme4's order


def fit(
    table: pd.DataFrame,
    formula: str,
    family: Family,
    dir: Path,
    timeout: float,
    predicted: pd.DataFrame | None = None,
) -> Fit:
    """Fits `formula` to `table` by lme4, its files in `dir`, and stops it after `timeout` seconds.
    The fit predicts the rows of `predicted`, whose columns are the table's.
    A formula without a random term is a model documented in words, and runs no fit.
    Raises where R ends without a fit's output or lme4 differs from its pin."""
    if '|' not in formula:
        return Fit('no_formula')
    dir.mkdir(parents=True, exist_ok=True)
    model = {'formula': formula, 'family': family, 'timeout': timeout}
    if predicted is not None:
        predicted.to_csv(dir / 'predicted.csv', index=False)
        model['predicted'] = 'predicted.csv'
    _write(table, model, dir)
    _run_r('fit', dir)
    return _read(dir, predicted)


def build_design(table: pd.DataFrame, formula: str, family: Family) -> Design:
    """Returns the design lme4 builds from `formula` on `table`, both read as `fit` reads them.
    Raises where lme4 refuses the formula or differs from its pin."""
    with tempfile.TemporaryDirectory() as temporary:
        dir = Path(temporary)
        _write(table, {'formula': formula, 'family': family}, dir)
        _run_r('design', dir)
        return _read_design(dir)


# =====================================================================================
# table and model -> table.csv, input.json -> R
# =====================================================================================


def _write(table: pd.DataFrame, model: dict, dir: Path) -> None:
    """R reads a categorical column's values as text and applies its levels in order,
    where it would sort them itself."""
    table.to_csv(dir / 'table.csv', index=False)
    levels = {}
    ordered = []
    for column in table.columns:
        dtype = table[column].dtype
        if isinstance(dtype, pd.CategoricalDtype):
            levels[column] = [str(level) for level in dtype.categories]  # as the CSV writes them
            if dtype.ordered:
                ordered.append(column)
    model = model | {'levels': levels, 'ordered': ordered}
    (dir / 'input.json').write_text(json.dumps(model, indent=2))


def _run_r(mode: Literal['fit', 'design'], dir: Path) -> None:
    """Raises with R's log where R ends in an error, which a design in a temporary directory
    would otherwise take with it."""
    with open(dir / 'R.log', 'w') as log:
        ended = subprocess.run(
            ['Rscript', _HERE / 'lme4.R', mode, dir], stdout=log, stderr=subprocess.STDOUT
        )
    if ended.returncode != 0:
        raise RuntimeError(f'lme4.R {mode} ended in an error:\n{(dir / "R.log").read_text()}')


# =====================================================================================
# R's output -> the fit or the design
# =====================================================================================


def _read_output(dir: Path) -> dict:
    """Returns R's output without lme4's version, which it checks against the pin."""
    output = json.loads((dir / 'output.json').read_text())
    lme4 = output.pop('lme4')
    if lme4 != LME4:
        raise RuntimeError(f'lme4 {lme4} differs from the pin {LME4}')
    return output


def _read(dir: Path, predicted: pd.DataFrame | None) -> Fit:
    output = _read_output(dir)
    if 'predictions' in output:  # a fit that ended with estimates and predicted rows
        output['predictions'] = pd.DataFrame(output['predictions'], index=predicted.index)
        # JSON writes a mode of 0 as an integer, and a fold of unseen groups has no other
        modes = pd.DataFrame(output['modes'])
        output['modes'] = modes.astype({'mode': float, 'sd': float})
    terms = []
    for term in output['terms']:
        correlations = tuple(tuple(row) for row in term['correlations'])
        terms.append(
            Term(term['factor'], tuple(term['columns']), tuple(term['variances']), correlations)
        )
    fixed = {name: tuple(estimate) for name, estimate in output['fixed'].items()}
    return Fit(**output | {'fixed': fixed, 'terms': tuple(terms)})


def _read_design(dir: Path) -> Design:
    built = _read_output(dir)
    factors = []
    for factor in built['factors']:
        terms = tuple(tuple(columns) for columns in factor['terms'])
        z = np.array(factor['Z'], dtype=float)
        codes = np.array(factor['codes']) - 1  # R counts levels from 1
        factors.append(Factor(factor['name'], terms, tuple(factor['levels']), z, codes))
    return Design(
        rows=np.array(built['rows']) - 1,  # R counts rows from 1
        y=np.array(built['y'], dtype=float),
        columns=tuple(built['columns']),
        X=np.array(built['X'], dtype=float),
        offset=np.array(built['offset'], dtype=float),
        factors=tuple(factors),
    )
