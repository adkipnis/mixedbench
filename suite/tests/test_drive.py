"""The driver (#68): one candidate's reference run by id or index, and the per-problem records
collected into `references.csv`.

The records are written as `references.run` writes `run.json`, under directories named apart
from the ids, since collect finds a record by the id inside it.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd
import pytest
from mixedbench.references import CAP, LEVELS
from mixedbench.registry.row import read_csv, write_csv

SCRIPTS = Path(__file__).resolve().parents[1]  # the suite's scripts
sys.path.insert(0, str(SCRIPTS))

from drive import Driver

CANDIDATES = {'zeta/a/1': 'hash-z', 'alpha/b/1': 'hash-a', 'mid/c/1': 'hash-m'}


def candidate_list(dir: Path) -> Path:
    file = dir / 'candidates.csv'
    table = pd.DataFrame(CANDIDATES.items(), columns=['id', 'contract_hash'])
    write_csv(table, file)
    return file


def write_record(
    dir: Path, name: str, id: str, outcome: str = 'passed', level: int = 0, hash: str = ''
) -> None:
    """A `run.json` with the outcome row and a trimmed rest of the record;
    its contract hash the listed one unless `hash` is given."""
    passed = outcome == 'passed'
    record = {
        'id': id,
        'contract_hash': hash or CANDIDATES[id],
        'level': level,
        'outcome': outcome,
        'rhat': 1.002 if passed else None,
        'ess_bulk': 1200.0 if passed else None,
        'ess_tail': 900.0 if passed else None,
        'divergences': 0 if passed else None,
        'brms': '2.23.0',
        'cmdstan': '2.40.0',
        'seed': 1,
        'levels': [],
    }
    (dir / name).mkdir(parents=True)
    (dir / name / 'run.json').write_text(json.dumps(record))


def sbatch_options() -> dict[str, str]:
    """The `#SBATCH --name=value` lines of drive.sbatch."""
    script = SCRIPTS / 'drive.sbatch'
    options = {}
    for line in script.read_text().splitlines():
        if line.startswith('#SBATCH --'):
            name, value = line.removeprefix('#SBATCH --').split('=', 1)
            options[name] = value
    return options


# =====================================================================================
# collect
# =====================================================================================
def test_collect_writes_one_row_per_candidate_in_candidate_order(tmp_path):
    """`references.csv` is read beside the candidate list, so it keeps the list's order,
    whatever order the records lie in on disk.
    A failed run is a row too, and a record of an id off the list is none."""
    references = tmp_path / 'references'
    write_record(references, '0a', 'mid/c/1', outcome='cap', level=2)
    write_record(references, '0b', 'alpha/b/1', outcome='passed', level=1)
    write_record(references, '0c', 'zeta/a/1', outcome='passed')
    write_record(references, '0d', 'gone/d/1', hash='hash-g')
    driver = Driver(candidate_list(tmp_path), references)
    driver.collect(tmp_path / 'references.csv')
    written = read_csv(tmp_path / 'references.csv')
    assert list(written.columns) == [
        'id',
        'contract_hash',
        'level',
        'outcome',
        'rhat',
        'ess_bulk',
        'ess_tail',
        'divergences',
        'brms',
        'cmdstan',
    ]
    assert list(written['id']) == ['zeta/a/1', 'alpha/b/1', 'mid/c/1']
    assert list(written['outcome']) == ['passed', 'passed', 'cap']
    assert list(written['level']) == ['0', '1', '2']
    assert list(written['divergences']) == ['0', '0', '']  # counts, not floats beside a cap


def test_collect_refuses_while_a_candidate_has_no_record_of_its_listed_hash(tmp_path):
    """A missing row would read as a problem never run, so nothing is written until every
    candidate has its record.
    A run made before the problem's hash moved is no record of the listed problem."""
    references = tmp_path / 'references'
    write_record(references, '0a', 'zeta/a/1')
    write_record(references, '0b', 'alpha/b/1', hash='hash-old')  # mid/c/1 never ran
    driver = Driver(candidate_list(tmp_path), references)
    with pytest.raises(ValueError, match='2 of 3 candidates .* alpha/b/1, mid/c/1$'):
        driver.collect(tmp_path / 'references.csv')
    assert not (tmp_path / 'references.csv').exists()


# =====================================================================================
# freeze
# =====================================================================================
def test_freeze_writes_the_candidates_whose_record_passed_in_list_order(tmp_path):
    """`problems.csv` lists the suite's members, the candidates whose reference passed
    (ADR 0002), with the list's columns."""
    references = tmp_path / 'references'
    write_record(references, '0a', 'mid/c/1', outcome='passed')
    write_record(references, '0b', 'alpha/b/1', outcome='bar', level=3)
    write_record(references, '0c', 'zeta/a/1', outcome='passed')
    driver = Driver(candidate_list(tmp_path), references)
    driver.collect(tmp_path / 'references.csv')
    driver.freeze(tmp_path / 'references.csv', tmp_path / 'problems.csv')
    written = read_csv(tmp_path / 'problems.csv')
    assert list(written.columns) == ['id', 'contract_hash']
    assert list(written['id']) == ['zeta/a/1', 'mid/c/1']


def test_freeze_refuses_references_collected_for_another_list(tmp_path):
    """An admission after the collect leaves `references.csv` stale, as refusing
    wids_diabetes_mellitus did (#160), so nothing is written until it is collected again."""
    references = tmp_path / 'references'
    for name, id in zip(['0a', '0b', '0c'], CANDIDATES):
        write_record(references, name, id)
    driver = Driver(candidate_list(tmp_path), references)
    driver.collect(tmp_path / 'references.csv')
    readmitted = tmp_path / 'readmitted.csv'
    write_csv(read_csv(tmp_path / 'candidates.csv').iloc[1:], readmitted)
    with pytest.raises(ValueError, match='collect'):
        Driver(readmitted, references).freeze(tmp_path / 'references.csv', tmp_path / 'p.csv')
    assert not (tmp_path / 'p.csv').exists()


# =====================================================================================
# run
# =====================================================================================
def test_an_index_names_the_candidate_at_that_position_and_an_id_names_itself(tmp_path):
    """A scheduler array task knows only its 0-based index; a rerun by hand names the id."""
    driver = Driver(candidate_list(tmp_path), tmp_path / 'references')
    assert driver._resolve_id('1') == 'alpha/b/1'
    assert driver._resolve_id('0') == 'zeta/a/1'
    assert driver._resolve_id('mid/c/1') == 'mid/c/1'


def test_the_job_asks_for_a_core_per_chain_and_the_cap_plus_a_quarter_hour():
    """Slurm reads its options literally, so drive.sbatch restates the ladder's cores and the cap.
    The quarter hour covers the pin check, the draws kept and the record."""
    options = sbatch_options()
    hours, minutes, seconds = options['time'].split(':')
    limit = int(hours) * 3600 + int(minutes) * 60 + int(seconds)
    cores = max(level['cores'] for level in LEVELS.values())
    assert int(options['cpus-per-task']) == cores
    assert limit == CAP + 15 * 60
