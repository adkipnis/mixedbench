"""handoff.py defines what passes between a problem and the R script that fits it.

A reference fits the full table.
A fit to one fold of a regime fits the rows the fold shows and predicts the rows it holds out.
Python writes the standardized table and the model for R.
The table's columns take aliases brms never rewrites (`y`, `x1`, `g1`, ...).
The model is written in JSON format: the formula, family and link, the prior per class,
a level's settings, the seed and the factors R summarizes.
Python reads back the draws by the aliases in brms's labels and the diagnostics of the fit.

contents:
---------
Fit       a fit to one fold of a regime, named as `Problem.standardized` takes it
Handoff   a problem's handoff to the R script and back

pipeline:
---------
a Problem, and a Fit or none for the reference
-> the aliases of its response, coded columns and factors      aliases
-> the aliased table, a fit's seen rows then its predicted     table, _select_predicted
-> the aliased table as CSV, the model as JSON                 write, formula
-> brms's draws and summaries under the contract's names       read, _contract_names
-> a fit's posterior predictive draws by the predicted rows     read_predictions
-> the diagnostics R reported                                  diagnostics
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from functools import cached_property
from itertools import combinations
from pathlib import Path

import pandas as pd
import pyreadr
from mixedbench.contract import Prior, Problem
from mixedbench.contract.problem import Regime

# =====================================================================================
# a fit
# =====================================================================================


@dataclass(frozen=True)
class Fit:
    """A fit to the rows one fold of a regime shows, named as `Problem.standardized` takes them.
    It predicts the rows the fold holds out: every one at level 0, and the test rows above it."""

    regime: Regime
    fold: int
    level: int = 0  # under `reveal`, the own rows of each held group the fit sees
    replication: int = 0  # under `reveal`, the order in which they are shown

    @property
    def path(self) -> Path:
        """Returns the fit's directory below its task's: its fold's, then its level's."""
        return Path(f'{self.regime}-{self.fold}', f'{self.level}-{self.replication}')


# =====================================================================================
# the handoff
# =====================================================================================


class Handoff:
    """A problem's handoff to the R script and back.

    brms rewrites column names such as `x[level]` or `a:b`, so R sees aliases instead:
    `y` for the response, `n` for a binomial model's trials,
    `x1`, `x2`, ... for the table's coded columns after `Intercept`,
    `g1`, `g2`, ... for the grouping factors.
    An interaction is a term of its parts' aliases, such as `x4:x3`, whose column brms builds.
    One with a repeated part is their product, `I(x1*x1)`, since R collapses `x1:x1` to `x1`.
    Each grouping factor is one term: `(x1 | g1)` for slopes correlated with its intercept,
    `(x1 || g1)` for uncorrelated ones and `(1 | g1)` without slopes.
    brms labels a variable by its class and aliases, such as `sd_g1__x1` or `r_g1[j,x1]`,
    where `j` is a group's code. The draws are renamed by these labels.
    Random effects for more than `FULL_GROUPS` groups are summarized instead of saving the draws.
    """

    FULL_GROUPS = 1000

    def __init__(self, problem: Problem, fit: Fit | None = None) -> None:
        self.problem = problem
        self.fit = fit  # none for the reference

    # ---------------------------------------------------------------------------------
    # problem -> aliases
    # ---------------------------------------------------------------------------------

    @cached_property
    def aliases(self) -> dict[str, str]:
        """Returns each alias's column."""
        aliases = {'y': self.problem.response}
        if self.problem.trials:
            aliases['n'] = self.problem.trials
        for i, column in enumerate(self.problem.list_coded()[1:], start=1):
            aliases[f'x{i}'] = column
        for i, factor in enumerate(self.problem.factors, start=1):
            aliases[f'g{i}'] = factor
        return aliases

    @cached_property
    def _alias_of(self) -> dict[str, str]:
        """Returns each column's alias, an interaction's being its term as R labels it."""
        alias_of = {'Intercept': 'Intercept'}
        for alias, column in self.aliases.items():
            alias_of[column] = alias
        # R lists a term's variables in the order they first appear in the formula,
        # which writes the design in order
        interactions = self.problem.find_interactions()
        appearances = []
        for column in self.problem.design[1:]:
            parts = [alias_of[part] for part in interactions.get(column, (column,))]
            appearances += [alias for alias in parts if alias not in appearances]
            if column in interactions:
                ordered = sorted(parts, key=appearances.index)
                if len(set(parts)) < len(parts):  # R collapses `x1:x1` to `x1`
                    alias_of[column] = f'I({"*".join(ordered)})'
                else:
                    alias_of[column] = ':'.join(ordered)
        return alias_of

    # ---------------------------------------------------------------------------------
    # aliases -> the aliased table
    # ---------------------------------------------------------------------------------

    @cached_property
    def table(self) -> pd.DataFrame:
        """Returns the standardized table R fits under the aliases, with the table's index.
        A fit's table holds the rows it sees, then the rows it predicts with a blank response,
        and its column `seen` tells them apart."""
        if self.fit is None:
            return self._alias(self.problem.standardized('full'))
        fit = self.fit
        seen = self.problem.standardized(fit.regime, fit.fold, fit.level, fit.replication)
        predicted = self._alias(self._select_predicted()).assign(y=math.nan, seen=False)
        return pd.concat([self._alias(seen).assign(seen=True), predicted])

    def _alias(self, standardized: pd.DataFrame) -> pd.DataFrame:
        return standardized[list(self.aliases.values())].set_axis(list(self.aliases), axis=1)

    def _select_predicted(self) -> pd.DataFrame:
        """Returns the held rows the fit predicts: every one at level 0, the test rows above it."""
        held = self.problem.held(self.fit.regime, self.fit.fold)
        if self.fit.level == 0:
            return held
        test = self.problem.table.loc[held.index, 'test']
        return held[test]

    # ---------------------------------------------------------------------------------
    # the aliased table -> table.csv, input.json
    # ---------------------------------------------------------------------------------

    def write(self, dir: Path, settings: dict) -> None:
        """Writes `table.csv` and `input.json` for the R script into `dir`.
        `settings` are a level's arguments to `brm()`."""
        self.table.to_csv(dir / 'table.csv', index=False)
        priors = {name: self._brms_prior(prior) for name, prior in self.problem.prior.items()}
        summarized = [self._alias_of[factor] for factor in self._summarized()]
        model = {
            'formula': self.formula,
            'family': self.problem.family,
            'link': self.problem.link,
            'prior': priors,
            'settings': settings,
            'seed': self.seed,
            'summarized': summarized,
        }
        (dir / 'input.json').write_text(json.dumps(model, indent=2))

    @property
    def formula(self) -> str:
        """Returns the model in brms syntax."""
        response = 'y | trials(n)' if self.problem.trials else 'y'
        covariates = [self._alias_of[column] for column in self.problem.design[1:]]
        fixed = covariates if covariates else ['1']
        random = [self._random_term(factor) for factor in self.problem.factors]
        predictors = ' + '.join(fixed + random)
        return f'{response} ~ {predictors}'

    def _random_term(self, factor: str) -> str:
        """`(x | g)` for slopes correlated with the intercept, `(x || g)` for uncorrelated ones."""
        g = self._alias_of[factor]
        slopes = [self._alias_of[column] for column in self.problem.slopes(factor)]
        if not slopes:
            return f'(1 | {g})'
        bars = '|' if factor in self.problem.correlations else '||'
        effects = ' + '.join(slopes)
        return f'({effects} {bars} {g})'

    @staticmethod
    def _brms_prior(prior: Prior) -> str:
        parameters = ', '.join(f'{p:g}' for p in prior.parameters)
        return f'{prior.distribution}({parameters})'

    @property
    def seed(self) -> int:
        """Returns the first 4 bytes of the id's sha256, modulo 2³¹ (R's integer range)."""
        digest = hashlib.sha256(self.problem.id.encode()).digest()
        return int.from_bytes(digest[:4], 'big') % 2**31

    def _summarized(self) -> list[str]:
        summarized = []
        for factor in self.problem.factors:
            if len(self.problem.levels[factor]) > self.FULL_GROUPS:
                summarized.append(factor)
        return summarized

    # ---------------------------------------------------------------------------------
    # draws.rds, locals_summary.rds -> the contract's names
    # ---------------------------------------------------------------------------------

    def read(self, dir: Path) -> dict[str, pd.DataFrame]:
        """Returns the draws R left in `dir` under the contract's names, per file they go to:
        `globals`, `locals` for the factors kept in full, `locals_summary` for the summarized."""
        raw = pyreadr.read_r(dir / 'draws.rds')[None]  # as brms named them
        names = self._contract_names()
        draws = raw.rename(columns=names)
        draws['chain'] = draws['chain'] - 1
        draws['draw'] = draws.pop('iteration') - 1  # within its chain
        files = {'globals': draws[['chain', 'draw', *self.problem.global_draws()]]}
        summarized = self._summarized()
        full = [factor for factor in self.problem.factors if factor not in summarized]
        if full:
            files['locals'] = draws[['chain', 'draw', *self._effects_of(full)]]
        if summarized:
            summary = self._read_summary(dir / 'locals_summary.rds')
            effects = summary.loc[self._effects_of(summarized)]
            files['locals_summary'] = effects.rename_axis('name').reset_index()
        return files

    def _contract_names(self) -> dict[str, str]:
        """Returns each brms variable's contract name, by the aliases in its label."""
        names = {'b_Intercept': 'Intercept', 'sigma': 'sigma'}
        for name in self.problem.parameters:
            if name.startswith('Intercept['):  # an ordinal model's thresholds
                names[f'b_{name}'] = name
        for column in self.problem.design[1:]:
            # brms's `rename()` drops brackets and writes `*` as `MU`: `I(x1*x1)` is `Ix1MUx1`
            label = self._alias_of[column].replace('(', '').replace(')', '').replace('*', 'MU')
            names[f'b_{label}'] = column
        # the factors' sds and correlations follow the fixed effects in `global_draws`, a block
        # per factor in order, so brms's labels in that order pair with them
        fixed = set(names.values())
        grouped = [name for name in self.problem.global_draws() if name not in fixed]
        labels = []
        for factor in self.problem.factors:
            labels += self._label_globals(factor)
        names |= dict(zip(labels, grouped, strict=True))
        local = self.problem.local_draws()
        for factor in self.problem.factors:
            names |= dict(zip(self._label_locals(factor), local[factor], strict=True))
        return names

    def _label_globals(self, factor: str) -> list[str]:
        """Returns brms's labels of `factor`'s sds and correlations, in the contract's order."""
        alias = self._alias_of
        g = alias[factor]
        labels = [f'sd_{g}__Intercept']
        for column in self.problem.slopes(factor):
            labels.append(f'sd_{g}__{alias[column]}')
        for a, b in combinations(self.problem.correlations.get(factor, ()), 2):
            labels.append(f'cor_{g}__{alias[a]}__{alias[b]}')
        return labels

    def _label_locals(self, factor: str) -> list[str]:
        """Returns brms's labels of `factor`'s random effects, in the contract's order: per
        effect, the intercept first, each group by its code."""
        alias = self._alias_of
        g = alias[factor]
        effects = ['Intercept'] + [alias[column] for column in self.problem.slopes(factor)]
        labels = []
        for effect in effects:
            labels += [f'r_{g}[{j},{effect}]' for j in range(len(self.problem.levels[factor]))]
        return labels

    def _effects_of(self, factors: list[str]) -> list[str]:
        local = self.problem.local_draws()
        names = []
        for factor in factors:
            names += local[factor]
        return names

    def _read_summary(self, file: Path) -> pd.DataFrame:
        """Returns an R summary indexed by the contract's names."""
        summary = pyreadr.read_r(file)[None]  # a row per variable, as brms named it
        summary['variable'] = summary['variable'].map(self._contract_names())
        return summary.set_index('variable')

    # ---------------------------------------------------------------------------------
    # predictions.rds -> draws by predicted row
    # ---------------------------------------------------------------------------------

    def read_predictions(self, dir: Path) -> pd.DataFrame:
        """Returns the posterior predictive draws R left in `dir`,
        a column per predicted row named by its index in the problem's table."""
        raw = pyreadr.read_r(dir / 'predictions.rds')[None]  # a column per predicted row, in order
        predicted = self.table.index[~self.table['seen']]
        draws = raw.iloc[:, 2:].astype('float64')
        draws.columns = [str(row) for row in predicted]
        draws.insert(0, 'chain', raw['chain'] - 1)
        draws.insert(1, 'draw', raw['iteration'] - 1)  # within its chain
        return draws

    # ---------------------------------------------------------------------------------
    # summary.rds, chains.rds, meta.rds -> diagnostics
    # ---------------------------------------------------------------------------------

    def diagnostics(self, dir: Path) -> dict:
        """Returns what R reported of a level it ran to its end,
        with each global parameter's R-hat and ESS under the contract's names.
        An R-hat or ESS that R could not compute stays NaN, so the bar fails on it."""
        summary = self._read_summary(dir / 'summary.rds')  # per global variable R summarized
        parameters = summary.loc[list(self.problem.global_draws())]
        chains = pyreadr.read_r(dir / 'chains.rds')[None]  # per chain, over every iteration
        meta = pyreadr.read_r(dir / 'meta.rds')[None]  # the random effects' worst R-hat and ESS
        return {
            'rhat': float(summary['rhat'].max(skipna=False)),
            'ess_bulk': float(summary['ess_bulk'].min(skipna=False)),
            'ess_tail': float(summary['ess_tail'].min(skipna=False)),
            'metric': chains['metric'].tolist(),
            'divergences': int(chains['divergences'].sum()),
            'treedepth_hits': int(chains['treedepth_hits'].sum()),
            'ebfmi': chains['ebfmi'].tolist(),
            'step_size': chains['step_size'].tolist(),
            'leapfrog_steps': chains['leapfrog_steps'].astype(int).tolist(),
            'acceptance': chains['acceptance'].tolist(),
            'warmup_seconds': chains['warmup_seconds'].tolist(),
            'sampling_seconds': chains['sampling_seconds'].tolist(),
            'rhat_locals': float(meta['rhat_locals'].iloc[0]),
            'ess_bulk_locals': float(meta['ess_bulk_locals'].iloc[0]),
            'ess_tail_locals': float(meta['ess_tail_locals'].iloc[0]),
            'by_parameter': parameters.to_dict(orient='index'),
        }
