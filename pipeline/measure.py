"""measure.py runs the measurement pass: the dimension survey's numbers that no agent types,
measured on each registry row's loaded table and written to the five measured files.
The Measurer holds what the five share: the loaded rows, those with a response,
the covariate columns with their types, each grouping factor's group-level columns
and the empty cells of two columns' levels.

pipeline:
---------
registry.csv and each row's loaded table
-> one row's table and what the measured files share  Measurer
-> a row per grouping factor                         dimensions.measure
-> a row per covariate column                        columns.measure
-> a row per covariate column and grouping factor    groups.measure
-> a row per pair of grouping factors                pairs.measure
-> a row per registry row's response                 responses.measure
-> the row's records in a file of its own            Measurement.run
-> the five measured files, in registry order        Measurement.collect

A merge measures nothing, so the pass and the summary after it run as a job of their own
before a release. A cluster array task measures one row, named by its index in registry.csv, so
that a crash costs one row; the collect writes the measured files and the summary. Run from the
repo root:

    uv run python -m pipeline.measure run 17
    uv run python -m pipeline.measure collect
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd
from mixedbench.contract import column_kind, digest_id, with_composites
from mixedbench.datasets import Loader
from mixedbench.registry.row import Row, read_csv, write_csv
from pipeline import columns, dimensions, groups, pairs, responses
from pipeline.schema import IDENTITY
from pipeline.sources import read_frame

HERE = Path(__file__).parent


# =====================================================================================
# measurer: one registry row's table and what the measured files share
# =====================================================================================
class Measurer:
    def __init__(self, table: pd.DataFrame, row: Row) -> None:
        self.row = row
        self.grouping_factors = row.grouping_factors
        self.loaded = table  # the response's missing share counts every loaded row
        measured = table[table[row.response].notna()]  # a PK table's dosing rows carry no response
        self.table = with_composites(measured, self.grouping_factors)
        self.identity = {k: getattr(row, k) for k in IDENTITY}
        taken = {row.response, row.trials, *self.grouping_factors, *row.ignore}
        self.column_names = [c for c in table.columns if c not in taken]
        self.column_types = {c: column_kind(self.table[c]) for c in self.column_names}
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

    @staticmethod
    def measure_empty_cells(pairs: pd.DataFrame) -> float:
        """The share of the two columns' level × level cells that hold no row."""
        cells = pairs.dropna().drop_duplicates()
        first, second = cells.columns
        m, k = cells[first].nunique(), cells[second].nunique()
        return round(1 - len(cells) / (m * k), 4)


# =====================================================================================
# pass: a registry row -> its measurements -> the five measured files
# =====================================================================================
class Measurement:
    """The measurement of a registry's rows, a records file each under `dir`."""

    MEASURED_COLUMNS = {
        'dimensions': dimensions.DIMENSION_COLUMNS,
        'columns': columns.COLUMN_COLUMNS,
        'column_factors': groups.COLUMN_FACTOR_COLUMNS,
        'factor_pairs': pairs.FACTOR_PAIR_COLUMNS,
        'responses': responses.RESPONSE_COLUMNS,
    }

    def __init__(self, root: Path, loader: Loader, dir: Path) -> None:
        self.root = root
        self.loader = loader
        self.dir = dir
        self.sources = read_frame(root).sources
        # a record keeps its row's cells, so the collect sees a row that changed since its run
        self.cells = read_csv(root / 'registry.csv').to_dict('records')
        self.rows = [Row.parse(cells) for cells in self.cells]

    def run(self, index: int) -> None:
        """Measures the row at `index` in registry order, replacing an earlier run of it."""
        row = self.rows[index]
        records = self.find_records(row)
        records.unlink(missing_ok=True)  # a run killed for memory leaves no earlier record behind
        table = self.loader.load(
            self.sources[row.source], row.object, row.types, row.stack, row.missing
        )
        measurer = Measurer(table, row)
        measured = {
            'cells': self.cells[index],
            'dimensions': dimensions.measure(measurer),
            'columns': columns.measure(measurer),
            'column_factors': groups.measure(measurer),
            'factor_pairs': pairs.measure(measurer),
            'responses': [responses.measure(measurer)],
        }
        self.dir.mkdir(parents=True, exist_ok=True)
        records.write_text(json.dumps(measured, indent=2))

    def collect(self) -> None:
        """Writes every row's records into the five measured files in registry order.
        Raises where a row was never run or changed since its run."""
        measured = {name: [] for name in self.MEASURED_COLUMNS}
        for row, cells in zip(self.rows, self.cells):
            records = json.loads(self.find_records(row).read_text())
            changed = [column for column in cells if records['cells'].get(column) != cells[column]]
            if changed:
                raise ValueError(f'{row.id}: {", ".join(changed)} changed since its run; rerun it')
            for name in self.MEASURED_COLUMNS:
                measured[name] += records[name]
        for name, header in self.MEASURED_COLUMNS.items():
            write_csv(pd.DataFrame(measured[name], columns=header), self.root / f'{name}.csv')

    def find_records(self, row: Row) -> Path:
        return self.dir / f'{digest_id(row.id)}.json'


# =====================================================================================
# main
# =====================================================================================
if __name__ == '__main__':
    # imported here: summarize imports the measured modules
    from pipeline.summarize import Summarizer

    # fmt: off
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', choices=('run', 'collect'), help='measure one row, or collect every row into the measured files and the summary')
    parser.add_argument('index', type=int, nargs='?', help='the row to measure, by its 0-based index in registry.csv')
    parser.add_argument('--registry', type=Path, default=HERE.parent / 'registry', help='folder holding sources.yaml and the census tables')
    parser.add_argument('--survey', type=Path, default=HERE.parent / 'registry', help='folder holding the duplicates and dropped tables')
    parser.add_argument('--dir', type=Path, default=HERE.parent / 'measure', help='folder of the rows\' records')
    args = parser.parse_args()
    # fmt: on
    measurement = Measurement(args.registry, Loader(args.registry / 'cache'), args.dir)
    if args.command == 'run':
        measurement.run(args.index)
    else:
        measurement.collect()
        Summarizer(args.registry, args.survey).flush()
