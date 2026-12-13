"""fits.py measures fits.csv: the documented model of each registry row with a continuous, binary
or count response, fitted by lme4, and its variance components, R² and ICC per grouping factor.

A cluster job fits one row, named by its index among the rows fitted, as a scheduler array task
knows it, into a directory of its own; the collect writes every row's records into fits.csv.
The merge leaves fits.csv as it is, and `measure.py` renders the summary from it.

pipeline:
---------
a registry row and its loaded table                    Fitter.run
-> the rows its source fitted                          Preparations.prepare
-> its formula fitted as written                       frequentist.fit
-> the variance components, R² and ICC per factor      measure_fit
-> each factor named as the registry names it          _name_factor
-> the row's records beside its cells                  Fitter.run
-> fits.csv, in registry order                         Fitter.collect

Run from the repo root:

    uv run python -m pipeline.fits run 17
    uv run python -m pipeline.fits collect
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

import pandas as pd
from mixedbench.contract import FAMILY, digest_id, find_holders, with_composites
from mixedbench.datasets import Loader
from mixedbench.frequentist import Fit, fit
from mixedbench.registry.installed import Preparations
from mixedbench.registry.row import Row, parts, read_csv, write_csv
from pipeline.frame import read_frame
from pipeline.schema import IDENTITY
from pipeline.utils import read_records, write_records

HERE = Path(__file__).parent

# =====================================================================================
# globals
# =====================================================================================
RESPONSE_TYPES = ('continuous', 'binary', 'count')  # the families lme4 fits by the contract's rule
TIMEOUT = 60 * 60  # seconds per fit
ROW_STATISTICS = (
    'sigma2_fixed', 'sigma2_random', 'sigma2_residual', 'sigma2_distribution', 'sd_eta',
    'r2_marginal', 'r2_conditional',
)  # fmt: skip
FACTOR_STATISTICS = ('q', 'sigma2', 'icc', 'icc_adjusted')
FIT_STATISTICS = ROW_STATISTICS + FACTOR_STATISTICS
# max |η̂| follows the released columns and is no summary axis: it flags a saturated link for
# tabdgp
FIT_COLUMNS = (
    *IDENTITY, 'factor', 'status', 'message', 'seconds', 'n_obs', 'family', 'family_doc',
    *FIT_STATISTICS, 'max_abs_eta',
)  # fmt: skip


# =====================================================================================
# the fits: a row -> its fit -> its records -> fits.csv
# =====================================================================================
class Fitter:
    """The fits of a registry's rows with a fitted response type, a directory each under `dir`."""

    def __init__(self, root: Path, loader: Loader, dir: Path) -> None:
        self.root = root
        self.loader = loader
        self.dir = dir
        self.sources = read_frame(root).sources
        # a record keeps its row's cells, so the collect sees a row that changed since its run
        self.rows = []
        self.cells = []
        for cells in read_csv(root / 'registry.csv').to_dict('records'):
            row = Row.parse(cells)
            if row.response_type in RESPONSE_TYPES:
                self.rows.append(row)
                self.cells.append(cells)
        fitted = {row.id for row in self.rows}
        self.preparations = Preparations(root / 'fits_preparation.csv')
        for id in self.preparations.listed:
            if id not in fitted:
                raise ValueError(f'fits_preparation.csv prepares {id}, which no fit takes')

    def run(self, index: int) -> None:
        """Fits the row at `index` among the rows fitted, replacing an earlier run of it."""
        row = self.rows[index]
        dir = self.find_dir(row)
        if dir.exists():  # no file of an earlier run stays beside this run's records
            shutil.rmtree(dir)
        dir.mkdir(parents=True)
        loaded = self.loader.load(
            self.sources[row.source], row.object, row.types, row.stack, row.missing
        )
        table = self.preparations.prepare(row, loaded)
        fitted = fit(table, row.formula, FAMILY[row.response_type][0], dir, TIMEOUT)
        records = measure_fit(row, fitted, table)
        write_records(dir / 'records.json', self.cells[index], {'fits': records})

    def collect(self) -> None:
        """Writes every row's records into fits.csv. Raises where a row was never run or changed
        since its run."""
        fits = []
        for row, cells in zip(self.rows, self.cells):
            fits += read_records(self.find_dir(row) / 'records.json', cells)['fits']
        # Int64: a blank would make the counts floats
        table = pd.DataFrame(fits, columns=FIT_COLUMNS).astype({'n_obs': 'Int64', 'q': 'Int64'})
        write_csv(table, self.root / 'fits.csv')

    def find_dir(self, row: Row) -> Path:
        return self.dir / digest_id(row.id)


# =====================================================================================
# fits.csv: a fit -> its components -> a row per factor
# =====================================================================================
def measure_fit(row: Row, fitted: Fit, table: pd.DataFrame) -> list[dict]:
    """A row per factor of the fit, its variance partition rounded.
    A fit without estimates leaves a row per registry factor, its statistics blank."""
    identity = {k: getattr(row, k) for k in IDENTITY}
    shared = {
        'status': fitted.status,
        'message': fitted.message,
        'seconds': _round_statistic(fitted.seconds),
        'n_obs': fitted.n_obs,
        'family': FAMILY[row.response_type][0],
        'family_doc': row.family,
    }
    if not fitted.estimated:
        return [identity | {'factor': factor} | shared for factor in row.grouping_factors]
    for statistic in (*ROW_STATISTICS, 'max_abs_eta'):
        shared[statistic] = _round_statistic(getattr(fitted, statistic))
    fits = []
    for factor, sigma2 in fitted.variances.items():
        per_factor = {
            'factor': _name_factor(factor, row, table),
            'q': fitted.q[factor],
            'sigma2': round(sigma2, 4),
            'icc': _round_statistic(fitted.icc.get(factor)),
            'icc_adjusted': _round_statistic(fitted.icc_adjusted.get(factor)),
        }
        fits.append(identity | shared | per_factor)
    return fits


def _round_statistic(value: float | None) -> float | None:
    """Rounds to four digits. A statistic the fit lacks stays blank: the residual of a generalized
    fit, or σ²_d and its shares where a Poisson fit's null model failed."""
    return None if value is None else round(value, 4)


def _name_factor(fitted: str, row: Row, table: pd.DataFrame) -> str:
    """The registry's grouping factor that groups the rows as the fitted factor does, else the
    fitted factor's own name. lme4 names a factor by its columns, `herd:region` for
    `(1 | region/herd)`, which groups the rows as `herd` does where every herd lies in one region."""
    if not set(parts(fitted)) <= set(table.columns):  # an expression, such as `factor(year)`
        return fitted
    for factor in row.grouping_factors:
        if _groups_alike(table, factor, fitted):
            return factor
    return fitted


def _groups_alike(table: pd.DataFrame, a: str, b: str) -> bool:
    """Whether two factors split the rows that observe both into the same groups."""
    if set(parts(a)) == set(parts(b)):
        return True
    composed = with_composites(table, (a, b))
    return len(find_holders(composed, a, b)) == 2


# =====================================================================================
# main
# =====================================================================================
if __name__ == '__main__':
    # fmt: off
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('run', 'collect'), help='fit one row, or collect every row into fits.csv')
    parser.add_argument('index', type=int, nargs='?', help='the row to fit, by its 0-based index among the rows fitted')
    parser.add_argument('--registry', type=Path, default=HERE.parent / 'registry', help='directory holding sources.yaml and the registry\'s files')
    parser.add_argument('--dir', type=Path, default=HERE.parent / 'fits', help='directory of the run directories')
    args = parser.parse_args()
    # fmt: on
    fitter = Fitter(args.registry, Loader(args.registry / 'cache'), args.dir)
    if args.command == 'run':
        fitter.run(args.index)
    else:
        fitter.collect()
