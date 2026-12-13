"""utils.py holds the helpers that several pipeline steps share.

contents:
---------
measure_empty_cells   the share of empty level × level cells, for two measured files
write_records         a run's records of a registry row, beside the row's cells
read_records          a run's records, refused where the row changed since the run
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
from mixedbench.registry.row import join_id


def measure_empty_cells(pairs: pd.DataFrame) -> float:
    """The share of the two columns' level × level cells that hold no row."""
    cells = pairs.dropna().drop_duplicates()
    first, second = cells.columns
    m, k = cells[first].nunique(), cells[second].nunique()
    return round(1 - len(cells) / (m * k), 4)


# =====================================================================================
# a run's records
# =====================================================================================
# a cluster task runs one registry row and a collect writes every row's records into a file;
# the cells kept beside the records show the collect a row that changed since its run.


def write_records(path: Path, cells: dict[str, str], records: dict[str, list[dict]]) -> None:
    """Writes a row's records, by the file they go into, beside the row's registry cells."""
    path.write_text(json.dumps({'cells': cells} | records, indent=2))


def read_records(path: Path, cells: dict[str, str]) -> dict[str, list[dict]]:
    """Reads a row's records by the file they go into.
    Raises where the row's registry cells differ from those of its run."""
    records = json.loads(path.read_text())
    recorded = records.pop('cells')
    changed = [column for column in cells if recorded.get(column) != cells[column]]
    if changed:
        id = join_id(cells['source'], cells['object'], cells['model_index'])
        raise ValueError(f'{id}: {", ".join(changed)} changed since its run; rerun it')
    return records
