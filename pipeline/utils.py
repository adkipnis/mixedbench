"""utils.py holds the helpers that several measured files share."""

from __future__ import annotations

import pandas as pd


def measure_empty_cells(pairs: pd.DataFrame) -> float:
    """The share of the two columns' level × level cells that hold no row."""
    cells = pairs.dropna().drop_duplicates()
    first, second = cells.columns
    m, k = cells[first].nunique(), cells[second].nunique()
    return round(1 - len(cells) / (m * k), 4)
