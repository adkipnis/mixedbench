"""fits.py runs the reveal's fits of a batch by lme4 or brms: a problem, a batch and its fits in,
each fit's predictions and its held groups' effects out.

The reveal asks for many fits of one batch: level 0 once and each level per replication.
They share the batch's scales and differ only in the rows they see, so one R session fits them
all from one table (`Problem.revealed`), where a call per fit would start R, read the table and,
for brms, check the program again each time.
brms compiles its program once per problem into `compiled`, as a fit's data change, not its
program; run a problem's batches one after another so that no two sessions compile at once.

A run writes into a directory of its own under `dir`, `run_<k>`, so a run stopped mid-batch
keeps the fits it finished (brms writes each fit as it ends) and a later run passes only the rest.

pipeline:
---------
a Problem, a batch and its fits
-> the fits not done yet                                    done, plan
-> the batch's aliased table and the model as JSON          _write
-> lme4.R or brms.R: per fit its rows, fit and outputs      _run
-> fits, predictions and groups over every run              read
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Literal

import pandas as pd

from mixedbench.contract import REPLICATIONS, Problem
from mixedbench.contract.problem import RANKS
from mixedbench.references.handoff import Handoff

_HERE = Path(__file__).parent
# a lighter sampler than the reference ladder's first level: one level, no climb.
# the diagnostics are kept per fit, so a fit that misses the reference bar is visible
LIGHT = {
    'chains': 4,
    'cores': 4,
    'warmup': 500,
    'draws': 500,
    'adapt_delta': 0.9,
    'max_treedepth': 10,
    'metric': 'diag_e',
}
Fitter = Literal['lme4', 'brms']
OUTPUTS = ('fits', 'predictions', 'groups')


def plan(
    problem: Problem, batch: int, replications: int = REPLICATIONS, top: int | None = None
) -> list[tuple[int, int]]:
    """Returns the batch's fits as (level, replication): level 0 once, as it sees no own row,
    then each level `Problem.reveal_levels` lists per replication."""
    levels = problem.reveal_levels(batch, top)
    return [(0, 0)] + [(level, r) for level in levels[1:] for r in range(replications)]


def run(
    problem: Problem,
    batch: int,
    fits: list[tuple[int, int]],
    dir: Path,
    fitter: Fitter,
    compiled: Path | None = None,
    settings: dict | None = None,
    timeout: float = 3600,
) -> dict[str, pd.DataFrame]:
    """Fits the batch's `fits` not done yet in `dir` and returns every fit done there.
    `compiled` is brms's directory for the problem's program; `settings` its sampler's
    (LIGHT by default); `timeout` lme4's seconds per fit.
    Raises where R ends in an error."""
    dir.mkdir(parents=True, exist_ok=True)
    finished = done(dir)
    todo = [fit for fit in fits if fit not in finished]
    if todo:
        work = dir / f'run_{len(list(dir.glob("run_*")))}'
        work.mkdir()
        handoff = Handoff(problem)
        _write(problem, handoff, batch, todo, work, fitter, settings or LIGHT, timeout)
        _run(fitter, work, compiled)
    return read(dir)


def done(dir: Path) -> set[tuple[int, int]]:
    """Returns the fits that ended in `dir`, with a fit or an error."""
    fits = read(dir)['fits']
    return set(zip(fits['level'].astype(int), fits['replication'].astype(int), strict=True))


def read(dir: Path) -> dict[str, pd.DataFrame]:
    """Returns `fits`, `predictions` and `groups` over every run in `dir`."""
    frames = {name: [] for name in OUTPUTS}
    for work in sorted(dir.glob('run_*')):
        for name in OUTPUTS:
            file = work / f'{name}.csv'
            if file.exists():
                frames[name].append(pd.read_csv(file))
    return {
        name: pd.concat(parts, ignore_index=True)
        if parts
        else pd.DataFrame(columns=['level', 'replication'])
        for name, parts in frames.items()
    }


def _write(
    problem: Problem,
    handoff: Handoff,
    batch: int,
    fits: list[tuple[int, int]],
    work: Path,
    fitter: Fitter,
    settings: dict,
    timeout: float,
) -> None:
    if problem.trials or problem.family not in ('gaussian', 'bernoulli', 'poisson'):
        raise ValueError(f'the reveal fits take no {problem.family} model')
    revealed = problem.revealed(batch)
    table = revealed[list(handoff.aliases.values())]
    table.columns = list(handoff.aliases)
    table = table.assign(
        row=revealed.index,
        held=revealed['held'],
        test=revealed['test'],
        **{rank: revealed[rank] for rank in RANKS},
    )
    table.to_csv(work / 'table.csv', index=False)
    factors = [handoff._alias_of[factor] for factor in problem.factors]
    model = {
        'formula': handoff._formula(),
        'family': problem.family,
        'link': problem.link,
        'factors': factors,
        'fits': [list(fit) for fit in fits],
        'seed': handoff.seed,
        'timeout': timeout,
    }
    if fitter == 'brms':
        model['prior'] = {name: handoff._brms_prior(p) for name, p in problem.prior.items()}
        model['settings'] = settings
    (work / 'input.json').write_text(json.dumps(model, indent=2))


def _run(fitter: Fitter, work: Path, compiled: Path | None) -> None:
    command = ['Rscript', _HERE / f'{fitter}.R', work]
    if fitter == 'brms':
        if compiled is None:
            raise ValueError('brms needs a directory for the compiled program')
        compiled.mkdir(parents=True, exist_ok=True)
        command.append(compiled)
    with open(work / 'R.log', 'w') as log:
        ended = subprocess.run(command, check=False, stdout=log, stderr=subprocess.STDOUT)
    if ended.returncode != 0 and not (work / 'fits.csv').exists():
        raise RuntimeError(f'{fitter}.R ended in an error:\n{(work / "R.log").read_text()[-4000:]}')
