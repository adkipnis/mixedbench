"""The contract is documented where agents and readers look: docs/registry.md names every column
and allowed value of the registry's files, the pipeline's README those of its unreleased
files."""

import re
from pathlib import Path
from typing import get_args

import pytest
from mixedbench.frequentist import Status
from mixedbench.registry.row import Family, ResponseType, Verified, read_csv
from pipeline.columns import COLUMN_COLUMNS
from pipeline.dimensions import DIMENSION_COLUMNS
from pipeline.fits import FIT_COLUMNS
from pipeline.flat import FLAT_COLUMN_COLUMNS, FLAT_COLUMNS, SCREEN_COLUMNS
from pipeline.groups import COLUMN_FACTOR_COLUMNS
from pipeline.pairs import FACTOR_PAIR_COLUMNS
from pipeline.responses import RESPONSE_COLUMNS
from pipeline.schema import ALLOWED, CANDIDATE_COLUMNS, TABLES

ROOT = Path(__file__).resolve().parents[2]
# UTF-8 on every platform: Windows reads cp1252 by default, which refuses registry.md
README = (ROOT / 'pipeline' / 'README.md').read_text(encoding='utf-8')
REGISTRY = (ROOT / 'docs' / 'registry.md').read_text(encoding='utf-8')
HOME = {
    'registry': REGISTRY,
    'excluded': REGISTRY,
    'duplicates': README,
    'dropped': README,
    'flat_verdicts': REGISTRY,  # beside the flat files a verdict decides membership of
    'flat_responses': REGISTRY,  # beside the flat files a response leaves
    'flat_types': REGISTRY,  # shipped beside the flat files it declares types for
    'types': REGISTRY,
}
MEASURED_COLUMNS = {
    'dimensions': DIMENSION_COLUMNS,
    'columns': COLUMN_COLUMNS,
    'column_factors': COLUMN_FACTOR_COLUMNS,
    'factor_pairs': FACTOR_PAIR_COLUMNS,
    'responses': RESPONSE_COLUMNS,
    'fits': FIT_COLUMNS,
    'flat': FLAT_COLUMNS,
    'flat_columns': FLAT_COLUMN_COLUMNS,
}


@pytest.mark.parametrize('table', list(TABLES))
def test_docs_document_every_column(table):
    for column in TABLES[table].columns:
        assert re.search(rf'`{column}`', HOME[table]), f'{table}.{column} undocumented'


@pytest.mark.parametrize('file', list(MEASURED_COLUMNS))
def test_registry_doc_documents_every_measured_column(file):
    for column in MEASURED_COLUMNS[file]:
        assert re.search(rf'`{column}`', REGISTRY), f'{file}.{column} undocumented'


@pytest.mark.parametrize('table', list(TABLES))
def test_docs_document_every_allowed_value(table):
    for column, values in ALLOWED[table].items():
        for value in values:
            assert f'`{value}`' in HOME[table], f'{table}.{column} value {value!r} undocumented'


def test_registry_doc_documents_the_row_vocabularies():
    """The registry's vocabularies are the package's row grammar and fit statuses, not
    schema.py's (#48)."""
    values = (*get_args(ResponseType), *get_args(Family), *get_args(Verified), *get_args(Status))
    for value in values:
        assert f'`{value}`' in REGISTRY, f'registry value {value!r} undocumented'


def test_readme_documents_the_candidates_and_the_frame():
    """The pull's two contracts (#19): every candidates.csv column, and every key of
    sources.yaml a hand edit may touch."""
    for column in CANDIDATE_COLUMNS:
        assert re.search(rf'`{column}`', README), f'candidates.{column} undocumented'
    for key in ('cap', 'seed', 'dropped', 'kind', 'name', 'pin', 'checksum', 'path'):
        assert re.search(rf'`{key}`', REGISTRY), f'sources.yaml key {key!r} undocumented'
    screens = set(read_csv(ROOT / 'registry' / 'candidates.csv')['screen'])
    for verdict in screens:
        assert f'`{verdict}`' in README, f'screen verdict {verdict!r} undocumented'


def test_readme_documents_the_flat_screen():
    for column in SCREEN_COLUMNS:
        assert re.search(rf'`{column}`', README), f'flat_screen.{column} undocumented'
