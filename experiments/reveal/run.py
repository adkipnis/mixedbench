"""reveal/run.py fits brms or lme4 to the rows each fold of the `reveal` and `groups` regimes shows,
and predicts the rows the fold holds out (#294).

A study is one fitter over one task list, in a directory of its own.
Its elements are the folds of its tasks: each of the `groups` regime at level 0, and each reveal
batch at level 0 and per replication at every level up to the first that shows all its own rows.
A Slurm array task runs the fits of one element in turn, so the fits of a fold share brms's program.
Every fit writes run.json last, and a rerun skips the fits that have one.

pipeline:
---------
plan: the tasks of a select call, or named ones
-> per task, its elements and their fits                list_fits, list_levels
-> each fit's cap, from its task's reference run        Study._set_cap
-> setup.json, refused where one differs                Study.plan
run: one element, or every stride-th from it
-> each fit without run.json, refused off the commit    Study.run, Study.list_pending
-> brms: predictions.parquet and run.json               references.run
-> lme4: predictions.parquet, modes.parquet, run.json   Study._fit_lme4
collect:
-> every run.json as a line of records.jsonl            Study.collect

Run from the repository root:

    uv run python experiments/reveal/run.py plan <dir> --fitter lme4 --select '{"family": ["gaussian", "bernoulli", "poisson"]}'
    uv run python experiments/reveal/run.py run <dir> <index> [--stride <n>]
    uv run python experiments/reveal/run.py collect <dir>
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from dataclasses import asdict
from pathlib import Path
from typing import Literal, get_args

import pandas as pd
from mixedbench import frequentist, references, suite
from mixedbench.contract import REPLICATIONS, REVEAL_LEVELS, Problem, digest_id
from mixedbench.contract.problem import RANKS, Regime
from mixedbench.references import Fit
from mixedbench.references.handoff import Handoff

CACHE = Path('registry/cache')
REFERENCES = Path('references/1.1')  # the reference runs, whose seconds set a brms fit's cap
LME4_TIMEOUT = 60 * 60  # seconds per fit, as pipeline/fits.py's
REGIMES: tuple[Regime, ...] = ('groups', 'reveal')
Fitter = Literal['brms', 'lme4']

# =====================================================================================
# the fits of a fold
# =====================================================================================


def list_fits(table: pd.DataFrame, regime: Regime, fold: int) -> list[Fit]:
    """Returns a fold's fits: one of a `groups` fold, and of a reveal batch one at level 0, which
    sees no own row, and one per replication at each level above it."""
    if regime == 'groups':
        return [Fit('groups', fold)]
    fits = [Fit('reveal', fold)]
    for level in list_levels(table, fold)[1:]:
        fits += [Fit('reveal', fold, level, replication) for replication in range(REPLICATIONS)]
    return fits


def list_levels(table: pd.DataFrame, batch: int) -> tuple[int, ...]:
    """Returns 0 and the reveal levels up to the first that shows every own row of the batch's
    largest group, since a level above it shows no new row."""
    ranks = table.loc[table['reveal'] == batch, RANKS[0]]  # -1 off the own rows
    largest = int(ranks.max()) + 1  # the own rows of the batch's largest group
    levels = [0]
    for level in REVEAL_LEVELS:
        if levels[-1] >= largest:
            break
        levels.append(level)
    return tuple(levels)


# =====================================================================================
# the study
# =====================================================================================


class Study:
    """One fitter over a task list, in a directory of its own.
    Its setup.json holds the fitter, the commit, the pins, the tasks and per element its fits and
    their cap."""

    def __init__(self, dir: Path) -> None:
        self.dir = dir
        self.setup = dir / 'setup.json'

    # ---------------------------------------------------------------------------------
    # tasks -> elements -> setup.json
    # ---------------------------------------------------------------------------------

    def plan(
        self, fitter: Fitter, ids: list[str], select: dict | None, multiple: float | None
    ) -> None:
        """Writes setup.json, refusing to replace one that differs: a changed setup starts a new
        study in a directory of its own."""
        elements = []
        for id in ids:
            problem = suite.load(id, CACHE)
            cap = self._set_cap(fitter, id, multiple)
            for regime in REGIMES:
                for fold in range(len(problem.scales[regime])):
                    fits = list_fits(problem.table, regime, fold)
                    pairs = [[fit.level, fit.replication] for fit in fits]
                    elements.append(
                        {'id': id, 'regime': regime, 'fold': fold, 'cap': cap, 'fits': pairs}
                    )
        pins = {'lme4': frequentist.LME4} if fitter == 'lme4' else references.read_pins()
        setup = {
            'fitter': fitter,
            'commit': _read_commit(),
            'pins': pins,
            'select': select,
            'ids': ids,
            'multiple': multiple,
            'elements': elements,
        }
        if self.setup.exists() and json.loads(self.setup.read_text()) != setup:
            raise RuntimeError(
                f'{self.setup} holds another setup: plan this one in a new directory'
            )
        self.dir.mkdir(parents=True, exist_ok=True)
        self.setup.write_text(json.dumps(setup))
        fits = sum(len(element['fits']) for element in elements)
        print(f'{len(ids)} tasks, {len(elements)} elements, {fits} fits')

    @staticmethod
    def _set_cap(fitter: Fitter, id: str, multiple: float | None) -> float:
        """Returns a fit's seconds: lme4's limit, or for brms a multiple of the seconds its task's
        reference run took over the ladder, the runner's cap without a multiple."""
        if fitter == 'lme4':
            return LME4_TIMEOUT
        if multiple is None:
            return references.CAP
        record = json.loads((REFERENCES / digest_id(id) / 'run.json').read_text())
        seconds = sum(level['seconds'] for level in record['levels'])
        return multiple * seconds

    # ---------------------------------------------------------------------------------
    # setup.json -> an element's fits without a record -> run.json
    # ---------------------------------------------------------------------------------

    def run(self, index: int, stride: int | None) -> None:
        """Runs the fits without a record of element `index`, and with `stride` those of every
        stride-th element after it. Refuses where the code differs from the setup's commit."""
        setup = json.loads(self.setup.read_text())
        commit = _read_commit()
        if commit != setup['commit']:
            raise RuntimeError(f'the setup ran at {setup["commit"]}, the code is at {commit}')
        elements = setup['elements']
        chosen = [elements[index]] if stride is None else elements[index::stride]
        for element in chosen:
            problem = suite.load(element['id'], CACHE)
            for fit in self.list_pending(element):
                match setup['fitter']:
                    case 'brms':
                        ending = references.run(problem, self.dir, fit, element['cap']).outcome
                    case 'lme4':
                        ending = self._fit_lme4(problem, fit, element['cap'])
                print(f'{problem.id} {fit}: {ending}', flush=True)

    def list_pending(self, element: dict) -> list[Fit]:
        """Returns the element's fits without a record, run.json, which a fit writes last."""
        pending = []
        for fit in self._list_element_fits(element):
            if not self._locate_record(element['id'], fit).exists():
                pending.append(fit)
        return pending

    def _fit_lme4(self, problem: Problem, fit: Fit, timeout: float) -> frequentist.Status:
        """Fits the rows the handoff shows brms, and predicts the rows brms predicts."""
        dir = self.dir / digest_id(problem.id) / fit.path
        if dir.exists():  # no file of an earlier, unfinished fit stays beside this fit's record
            shutil.rmtree(dir)
        handoff = Handoff(problem, fit)
        table = handoff.table
        seen = table['seen']
        columns = table.columns.drop('seen')
        fitted = frequentist.fit(
            table.loc[seen, columns],
            handoff.formula,
            problem.family,
            dir,
            timeout,
            table.loc[~seen, columns],
        )
        if fitted.estimated:
            predictions = fitted.predictions.rename_axis('row').reset_index()
            predictions.to_parquet(dir / 'predictions.parquet', index=False)
            fitted.modes.to_parquet(dir / 'modes.parquet', index=False)
        record = {'id': problem.id, 'fit': asdict(fit), 'cap': timeout} | asdict(fitted)
        del record['predictions'], record['modes']  # in their parquet files
        record['lme4'] = frequentist.LME4
        (dir / 'run.json').write_text(json.dumps(record, indent=2))
        return fitted.status

    # ---------------------------------------------------------------------------------
    # every run.json -> records.jsonl
    # ---------------------------------------------------------------------------------

    def collect(self, out: Path) -> None:
        """Writes every fit's record as a line of `out`, with the study's fitter and commit,
        and prints the elements with fits left to run, for a resubmission."""
        setup = json.loads(self.setup.read_text())
        study = {'fitter': setup['fitter'], 'commit': setup['commit']}
        lines = []
        unfinished = []
        for index, element in enumerate(setup['elements']):
            for fit in self._list_element_fits(element):
                record = self._locate_record(element['id'], fit)
                if record.exists():
                    lines.append(json.dumps(study | json.loads(record.read_text())))
                elif index not in unfinished:
                    unfinished.append(index)
        out.write_text(''.join(f'{line}\n' for line in lines))
        print(f'{len(lines)} records written to {out}')
        print(f'{len(unfinished)} elements with fits left: {",".join(map(str, unfinished))}')

    # ---------------------------------------------------------------------------------
    # shared steps
    # ---------------------------------------------------------------------------------

    @staticmethod
    def _list_element_fits(element: dict) -> list[Fit]:
        fits = []
        for level, replication in element['fits']:
            fits.append(Fit(element['regime'], element['fold'], level, replication))
        return fits

    def _locate_record(self, id: str, fit: Fit) -> Path:
        return self.dir / digest_id(id) / fit.path / 'run.json'


def _read_commit() -> str:
    process = subprocess.run(
        ['git', 'rev-parse', 'HEAD'], capture_output=True, text=True, check=True
    )
    return process.stdout.strip()


# =====================================================================================
# main
# =====================================================================================

if __name__ == '__main__':
    # fmt: off
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest='command', required=True)
    plan = commands.add_parser('plan', help='the setup of a study, refused where one differs')
    plan.add_argument('dir', type=Path, help="the study's directory")
    plan.add_argument('--fitter', choices=get_args(Fitter), required=True)
    tasks = plan.add_mutually_exclusive_group(required=True)
    tasks.add_argument('--select', type=json.loads, help="suite.select's arguments as JSON")
    tasks.add_argument('--ids', nargs='+', help='the tasks by id, as for the timing run')
    plan.add_argument('--multiple', type=float, help="a brms fit's cap over its task's reference seconds; the runner's CAP without")
    run = commands.add_parser('run', help='the fits of one element, or of every stride-th from it')
    run.add_argument('dir', type=Path, help="the study's directory")
    run.add_argument('index', type=int, help="the element's 0-based index in setup.json")
    run.add_argument('--stride', type=int, help="an array's size, so that its tasks share the elements")
    collect = commands.add_parser('collect', help='every record into one JSONL file')
    collect.add_argument('dir', type=Path, help="the study's directory")
    collect.add_argument('--out', type=Path, help="records.jsonl in the study's directory without")
    args = parser.parse_args()
    # fmt: on
    study = Study(args.dir)
    match args.command:
        case 'plan':
            ids = args.ids or list(suite.select(**args.select)['id'])
            study.plan(args.fitter, ids, args.select, args.multiple)
        case 'run':
            study.run(args.index, args.stride)
        case 'collect':
            study.collect(args.out or args.dir / 'records.jsonl')
