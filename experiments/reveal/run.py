"""reveal/run.py fits brms or lme4 to the rows each fold of the `reveal` and `groups` regimes shows,
and predicts the rows the fold holds out (#294).

A study is one fitter over one task list, in a directory of its own.
Its elements are the folds of its tasks: each of the `groups` regime at level 0, and each reveal
batch at every level up to the first that shows all its own rows. A level that shows no own row or
all of them is fitted once, since the rows' order cannot change it; each level between, once per
replication.
A subset keeps the first reveal batches, the levels up to a top one and the first replications.
A Slurm array task runs the fits of one element in turn, so the fits of a fold share brms's program.
Every fit writes run.json last, and a rerun skips the fits that have one.

pipeline:
---------
plan: the tasks of a select call, or named ones
-> per task, its elements and their fits                list_fits, count_own_rows, list_levels
-> each fit's cap, from its task's reference run        Study._read_cap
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
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Literal, get_args

import pandas as pd
from mixedbench import frequentist, references, suite
from mixedbench.contract import REPLICATIONS, REVEAL_LEVELS, Problem, digest_id
from mixedbench.contract.problem import RANKS, Regime
from mixedbench.references.handoff import Fit, Handoff

CACHE = Path('registry/cache')
REFERENCES = Path('references/1.1')  # the reference runs, whose seconds set a brms fit's cap
# a brms fit's cap: a multiple of its task's reference seconds, and a floor, since a fit's start and
# compile outweigh a reference run of a minute
MULTIPLE = 3
FLOOR = 10 * 60  # seconds
REGIMES: tuple[Regime, ...] = ('groups', 'reveal')
Fitter = Literal['brms', 'lme4']

# =====================================================================================
# the fits of a fold
# =====================================================================================


def count_own_rows(table: pd.DataFrame, batch: int) -> int:
    """Returns the own rows of the batch's largest group."""
    ranks = table.loc[table['reveal'] == batch, RANKS[0]]  # -1 off the own rows
    return int(ranks.max()) + 1


def list_levels(largest: int) -> tuple[int, ...]:
    """Returns 0 and the reveal levels up to the first that shows all `largest` own rows,
    since a level above it shows no new row."""
    levels = [0]
    for level in REVEAL_LEVELS:
        if levels[-1] >= largest:
            break
        levels.append(level)
    return tuple(levels)


def list_fits(
    table: pd.DataFrame,
    regime: Regime,
    fold: int,
    top: int = REVEAL_LEVELS[-1],
    replications: int = REPLICATIONS,
) -> list[Fit]:
    """Returns a fold's fits: one of a `groups` fold. A reveal batch has one at level 0, which
    sees no own row, and one at a level that shows every own row of its largest group, since
    their order cannot change either; each level between has one per replication.
    A subset stops at level `top` and fits the first `replications` of each level between."""
    if regime == 'groups':
        return [Fit('groups', fold)]
    largest = count_own_rows(table, fold)
    fits = [Fit('reveal', fold)]
    for level in list_levels(largest)[1:]:
        if level > top:
            break
        count = 1 if level >= largest else replications
        fits += [Fit('reveal', fold, level, replication) for replication in range(count)]
    return fits


# =====================================================================================
# the study
# =====================================================================================


class Study:
    """One fitter over a task list, in a directory of its own.
    Its setup.json holds the fitter, the commit, the pins, the tasks, the subset and per element
    its fits and their cap."""

    def __init__(self, dir: Path) -> None:
        self.dir = dir
        self.setup = dir / 'setup.json'

    # ---------------------------------------------------------------------------------
    # tasks -> elements -> setup.json
    # ---------------------------------------------------------------------------------

    def plan(
        self,
        fitter: Fitter,
        ids: list[str],
        select: dict | None,
        *,
        batches: int | None,
        top: int,
        replications: int,
    ) -> None:
        """Writes setup.json, refusing to replace one that differs: a changed setup starts a new
        study in a directory of its own.
        A subset keeps the first `batches` reveal batches, all of them if None, the levels up to
        `top` and the first `replications` of each."""
        elements = []
        for id in ids:
            problem = suite.load(id, CACHE)
            cap = self._read_cap(fitter, id)
            for regime in REGIMES:
                folds = range(len(problem.scales[regime]))
                if regime == 'reveal':
                    folds = folds[:batches]
                for fold in folds:
                    fits = list_fits(problem.table, regime, fold, top, replications)
                    pairs = [[fit.level, fit.replication] for fit in fits]
                    elements.append(
                        {'id': id, 'regime': regime, 'fold': fold, 'cap': cap, 'fits': pairs}
                    )
        pins = {'lme4': frequentist.LME4} if fitter == 'lme4' else references.read_pins()
        setup = {
            'fitter': fitter,
            'commit': self._read_commit(),
            'pins': pins,
            'select': select,
            'ids': ids,
            'batches': batches,
            'top': top,
            'replications': replications,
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
    def _read_cap(fitter: Fitter, id: str) -> float:
        """Returns a fit's seconds: lme4's limit, or for brms a multiple of the seconds its task's
        reference run took over the ladder, and at least the floor."""
        if fitter == 'lme4':
            return frequentist.TIMEOUT
        record = json.loads((REFERENCES / digest_id(id) / 'run.json').read_text())
        seconds = sum(level['seconds'] for level in record['levels'])
        return max(MULTIPLE * seconds, FLOOR)

    # ---------------------------------------------------------------------------------
    # setup.json -> an element's fits without a record -> run.json
    # ---------------------------------------------------------------------------------

    def run(self, index: int, stride: int | None) -> None:
        """Runs the fits without a record of element `index`, and with `stride` those of every
        stride-th element after it. Refuses where the code differs from the setup's commit."""
        setup = json.loads(self.setup.read_text())
        commit = self._read_commit()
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
            if not (self._locate_dir(element['id'], fit) / 'run.json').exists():
                pending.append(fit)
        return pending

    def _fit_lme4(self, problem: Problem, fit: Fit, cap: float) -> frequentist.Status:
        """Fits the rows the handoff shows brms, and predicts the rows brms predicts.
        lme4's working files stay in a temporary directory, and its log beside the record."""
        dir = self._locate_dir(problem.id, fit)
        if dir.exists():  # no file of an earlier, unfinished fit stays beside this fit's record
            shutil.rmtree(dir)
        dir.mkdir(parents=True)
        handoff = Handoff(problem, fit)
        table = handoff.table
        seen = table['seen']
        columns = table.columns.drop('seen')
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            fitted = frequentist.fit(
                table.loc[seen, columns],
                handoff.formula,
                problem.family,
                work,
                cap,
                table.loc[~seen, columns],
            )
            shutil.copy(work / 'R.log', dir / 'R.log')
        if fitted.estimated:
            predictions = fitted.predictions.rename_axis('row').reset_index()
            predictions.to_parquet(dir / 'predictions.parquet', index=False)
            fitted.modes.to_parquet(dir / 'modes.parquet', index=False)
        record = {'id': problem.id, 'fit': asdict(fit), 'cap': cap} | asdict(fitted)
        del record['predictions'], record['modes']  # in their parquet files
        # lme4 names the columns and factors by their aliases, as brms does
        record |= {'aliases': handoff.aliases, 'lme4': frequentist.LME4}
        (dir / 'run.json').write_text(json.dumps(record, indent=2))
        return fitted.status

    # ---------------------------------------------------------------------------------
    # every run.json -> records.jsonl
    # ---------------------------------------------------------------------------------

    def collect(self) -> None:
        """Writes every fit's record as a line of records.jsonl, with the study's fitter and
        commit, and prints the elements with fits left to run, for a resubmission."""
        setup = json.loads(self.setup.read_text())
        study = {'fitter': setup['fitter'], 'commit': setup['commit']}
        out = self.dir / 'records.jsonl'
        written = 0
        unfinished = []
        with open(out, 'w') as lines:
            for index, element in enumerate(setup['elements']):
                pending = self.list_pending(element)
                if pending:
                    unfinished.append(index)
                for fit in self._list_element_fits(element):
                    if fit not in pending:
                        record = self._locate_dir(element['id'], fit) / 'run.json'
                        lines.write(f'{json.dumps(study | json.loads(record.read_text()))}\n')
                        written += 1
        print(f'{written} records written to {out}')
        print(f'{len(unfinished)} elements with fits left: {",".join(map(str, unfinished))}')

    # ---------------------------------------------------------------------------------
    # shared steps
    # ---------------------------------------------------------------------------------

    @staticmethod
    def _read_commit() -> str:
        """Returns the commit the code runs at, and raises where a tracked file differs from it."""
        changed = subprocess.run(
            ['git', 'status', '--porcelain', '--untracked-files=no'],
            capture_output=True,
            text=True,
            check=True,
        )
        if changed.stdout:
            raise RuntimeError(f'the code differs from its commit:\n{changed.stdout}')
        head = subprocess.run(
            ['git', 'rev-parse', 'HEAD'], capture_output=True, text=True, check=True
        )
        return head.stdout.strip()

    @staticmethod
    def _list_element_fits(element: dict) -> list[Fit]:
        fits = []
        for level, replication in element['fits']:
            fits.append(Fit(element['regime'], element['fold'], level, replication))
        return fits

    def _locate_dir(self, id: str, fit: Fit) -> Path:
        return self.dir / digest_id(id) / fit.path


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
    plan.add_argument('--batches', type=int, help='a subset: the first reveal batches')
    plan.add_argument('--top', type=int, choices=(0, *REVEAL_LEVELS), default=REVEAL_LEVELS[-1], help='a subset: the reveal levels up to this one')
    plan.add_argument('--replications', type=int, choices=range(1, REPLICATIONS + 1), default=REPLICATIONS, help='a subset: the first replications of each level')
    run = commands.add_parser('run', help='the fits of one element, or of every stride-th from it')
    run.add_argument('dir', type=Path, help="the study's directory")
    run.add_argument('index', type=int, help="the element's 0-based index in setup.json")
    run.add_argument('--stride', type=int, help="an array's size, so that its tasks share the elements")
    collect = commands.add_parser('collect', help="every record into the study's records.jsonl")
    collect.add_argument('dir', type=Path, help="the study's directory")
    args = parser.parse_args()
    # fmt: on
    study = Study(args.dir)
    match args.command:
        case 'plan':
            ids = args.ids or list(suite.select(**args.select)['id'])
            study.plan(
                args.fitter,
                ids,
                args.select,
                batches=args.batches,
                top=args.top,
                replications=args.replications,
            )
        case 'run':
            study.run(args.index, args.stride)
        case 'collect':
            study.collect()
