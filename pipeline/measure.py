"""measure.py measures each registry row's loaded table into the five measured files and renders
the summary from them.

A merge measures nothing, so the measurement runs as a job of its own before a release. A
cluster array task measures one row, named by its index in registry.csv, so that a crash costs
one row; the collect writes the measured files and the summary.

pipeline:
---------
registry.csv, types.csv and each row's loaded table
-> one row's table and what the measured files share  Measurer
-> a row per grouping factor                         dimensions.measure
-> a row per covariate column                        columns.measure
-> a row per covariate column and grouping factor    groups.measure
-> a row per pair of grouping factors                pairs.measure
-> a row per registry row's response                 responses.measure
-> the row's records in a file of its own            Measurement.run
-> the five measured files, in registry order        Measurement.collect
-> quantiles.yaml and SUMMARY.md                     Summarizer.flush

Run from the repo root:

    uv run python -m pipeline.measure run 17
    uv run python -m pipeline.measure collect
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd
from mixedbench.contract import column_kind, digest_id, with_composites
from mixedbench.datasets import Loader
from mixedbench.registry.row import Row, read_csv, write_csv
from pipeline import columns, dimensions, groups, pairs, responses
from pipeline.frame import read_frame
from pipeline.schema import IDENTITY
from pipeline.summarize import Summarizer
from pipeline.utils import read_records, write_records

HERE = Path(__file__).parent
# each measured file's name -> the function that measures a row's records into it, and its
# header
MEASURED = {
    'dimensions': (dimensions.measure, dimensions.DIMENSION_COLUMNS),
    'columns': (columns.measure, columns.COLUMN_COLUMNS),
    'column_factors': (groups.measure, groups.COLUMN_FACTOR_COLUMNS),
    'factor_pairs': (pairs.measure, pairs.FACTOR_PAIR_COLUMNS),
    'responses': (responses.measure, responses.RESPONSE_COLUMNS),
}


# =====================================================================================
# measurer: one registry row's table and what the measured files share
# =====================================================================================
class Measurer:
    """One registry row's table and what the measured files share: the loaded rows, those with a
    response, the covariate columns with their types and each grouping factor's group-level
    columns.

    A covariate's type is the contract's, which codes the design, and its measured type, which
    columns.csv records, a declared count or ordered scale where types.csv declares one. The
    design reads the rows as loaded, as the contract builds it, and the statistics read them
    with the declared codes."""

    def __init__(
        self, table: pd.DataFrame, row: Row, declared: pd.DataFrame = columns.UNDECLARED
    ) -> None:
        self.row = row
        self.grouping_factors = row.grouping_factors
        taken = {row.response, row.trials, *self.grouping_factors, *row.ignore}
        self.column_names = [c for c in table.columns if c not in taken]
        self.loaded = table  # the response's missing share counts every loaded row
        measured = table[table[row.response].notna()]  # a PK table's dosing rows carry no response
        self.design = with_composites(measured, self.grouping_factors)
        covariates = declared[declared['column'].isin(self.column_names)]
        self.table, declared_types = columns.declare(self.design, covariates)
        self.identity = {k: getattr(row, k) for k in IDENTITY}
        self.column_types = {c: column_kind(self.design[c]) for c in self.column_names}
        self.measured_types = self.column_types | declared_types
        self.group_level = self.find_group_level()

    def find_group_level(self) -> dict[str, list[str]]:
        """Each grouping factor's group-level columns, those constant within its groups."""
        group_level = {}
        for grouping_factor in self.grouping_factors:
            grouped = self.table.groupby(grouping_factor, observed=True)
            group_level[grouping_factor] = [
                c for c in self.column_names if grouped[c].nunique().max() <= 1
            ]
        return group_level


# =====================================================================================
# measurement: a registry row -> its measurements -> the five measured files
# =====================================================================================
class Measurement:
    """The measurement of a registry's rows, a records file each under `dir`."""

    def __init__(self, root: Path, loader: Loader, dir: Path) -> None:
        self.root = root
        self.loader = loader
        self.dir = dir
        self.sources = read_frame(root).sources
        # a record keeps its row's cells, so the collect sees a row that changed since its run
        self.cells = read_csv(root / 'registry.csv').to_dict('records')
        self.rows = [Row.parse(cells) for cells in self.cells]
        self.declared = read_csv(root / 'types.csv')

    def run(self, index: int) -> None:
        """Measures the row at `index` in registry order, replacing an earlier run of it."""
        row = self.rows[index]
        records = self.find_records(row)
        records.unlink(missing_ok=True)  # a run killed for memory leaves no earlier record behind
        table = self.loader.load(
            self.sources[row.source], row.object, row.types, row.stack, row.missing
        )
        own = (self.declared['source'] == row.source) & (self.declared['object'] == row.object)
        measurer = Measurer(table, row, self.declared[own])
        measured = {}
        for name, (measure, _) in MEASURED.items():
            measured[name] = measure(measurer)
        self.dir.mkdir(parents=True, exist_ok=True)
        write_records(records, self.cells[index], measured)

    def collect(self) -> None:
        """Writes every row's records into the five measured files in registry order, then the
        summary. Raises where a row was never run or changed since its run."""
        measured = {name: [] for name in MEASURED}
        for row, cells in zip(self.rows, self.cells):
            records = read_records(self.find_records(row), cells)
            for name in MEASURED:
                measured[name] += records[name]
        for name, (_, header) in MEASURED.items():
            write_csv(pd.DataFrame(measured[name], columns=header), self.root / f'{name}.csv')
        Summarizer(self.root).flush()

    def find_records(self, row: Row) -> Path:
        return self.dir / f'{digest_id(row.id)}.json'


# =====================================================================================
# main
# =====================================================================================
if __name__ == '__main__':
    # fmt: off
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('run', 'collect'), help='measure one row, or collect every row into the measured files and the summary')
    parser.add_argument('index', type=int, nargs='?', help='the row to measure, by its 0-based index in registry.csv')
    parser.add_argument('--registry', type=Path, default=HERE.parent / 'registry', help='directory holding sources.yaml and the registry\'s files')
    parser.add_argument('--dir', type=Path, default=HERE.parent / 'measure', help='directory of the rows\' records')
    args = parser.parse_args()
    # fmt: on
    measurement = Measurement(args.registry, Loader(args.registry / 'cache'), args.dir)
    if args.command == 'run':
        measurement.run(args.index)
    else:
        measurement.collect()
