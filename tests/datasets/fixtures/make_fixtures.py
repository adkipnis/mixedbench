"""Builds the url and git fixtures for test_loader.py, test_readers.py and the help pages'
tests at the tag survey-archive-4 (m3#16). Rerun from the repo root:
    uv run python tests/datasets/fixtures/make_fixtures.py

`deposit.zip` is a data deposit: one `.csv` under `data/` and a codebook at the root.
`wide.zip` holds two wide tables: repeated measures as columns with one value missing, and
dyads whose two id columns swap between the directions. Its third table codes its missing
values: `-9` in three columns beside a change score of -9, `?` among the scores, and `-9` in a
column named `self`.
`example-c0ffee1.tar.gz` is a GitHub archive of repository `example` at revision `c0ffee1`:
`data/` holds a `.csv` with its own README, `formats/` an Excel, JSON and Stata file and the
awkward text files met in the pull (whitespace-aligned, latin-1, padded, a banner above the
table, a data `.txt`, R's write.table output), `stan/data/` a Stan data dict as `.json` and as `.json.zip` with its
`.info.json` in the sibling `stan/info/` (posteriordb's layout). `schools` is the csv served
from a URL without a suffix (figshare), `apnea.tsv.gz` a gzipped TSV (PMLB), `datasets.tar.gz`
a tarball of Arrow files (MixedModels.jl), `dataset_42.pq` OpenML's parquet rendering.
Timestamps are fixed so that rebuilding changes no bytes.
"""

from __future__ import annotations

import gzip
import io
import re
import tarfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.feather
import pyreadstat

FIXTURES = Path(__file__).parent
EPOCH = datetime(2026, 1, 1, tzinfo=UTC)

CODEBOOK = 'school: one of three schools A, B, C\nscore: test score\nsize: class size\n'
SCHOOLS = 'school;score;size\nA;10.5;20\nB;12.0;25\nA;9.5;20\nC;15.0;30\nB;11.0;25\n'
# repeated measures as columns, as HSAUR3's BtheB: a baseline, two occasions of two measures
BDI = 'subject,treatment,bdi.pre,bdi.2m,bdi.4m,wt2,wt4\ns1,TAU,29,2,,60,61\ns2,BtheB,32,16,24,70,72\ns3,TAU,25,20,19,80,79\n'
# one row per pair with a value in each direction, as a dyad study ships
DYADS = 'pair,a,b,gift_ab,gift_ba\np1,x,y,1,3\np2,y,z,2,4\n'
# missing values written as values, as rabe_hesketh's postnatal.dta (-9) and uci_349's scores (?)
CODED = 'subject,pre,dep1,dep2,change,score,self\ns1,12,10,-9,-9,55,4\ns2,-9,14,11,3,?,-9\ns3,9,-9,8,-1,70,2\n'
README = '# example\n\nRadon measurements by county.\n'
DATA_README = 'county: county name\nlog_radon: log radon level\nfloor: 0 basement, 1 first floor\n'
RADON = 'county,log_radon,floor\nAnoka,0.8,0\nAnoka,1.1,1\nClay,1.9,0\nClay,1.6,0\nClay,2.1,1\n'
# a Stan data dict: N-length arrays are the table, an N-row matrix its numbered columns,
# J-length arrays, scalars and a 3-d array are not; `meta.json` is a dict without arrays
STAN = (
    '{"N": 5, "J": 2, "county": [1, 1, 2, 2, 2], "log_radon": [0.8, 1.1, 1.9, 1.6, 2.1],'
    ' "floor": [0, 1, 0, 0, 1], "u": [0.5, -0.3], "X": [[1, 0], [1, 1], [1, 0], [1, 0], [1, 1]],'
    ' "Z": [[[1, 2]], [[3, 4]], [[5, 6]], [[7, 8]], [[9, 0]]]}'
)
META = '{"name": "radon", "N": 5}'
INIT = '{"alpha": [0.1, 0.2], "beta": 0.5}'  # Stan initial values beside the data, no data
STAN_INFO = '{"name": "radon", "description": "Radon by county.\\n - county: county id"}'
# whitespace-aligned columns, as the ARM `.dat` files: the sniffer takes one space as the
# separator and then miscounts the fields
SCHOOLS_DAT = 'school estimate sd\nA  28  15\nB   8  10\nC  -3  16\n'
DEGREES = b'temp \xb0C,site\n1.5,A\n2.5,B\n'  # latin-1, not UTF-8
# the first lines of the PyMC examples' ice-core csv, a banner above the table: no reading
# makes a table of it (`notes.csv`, kept beside this script)
NOTES = (FIXTURES / 'notes.csv').read_bytes()
# a header separated by comma and space and values padded with spaces, as the ARM `.dat`
# files, `NA` for missing, and a byte-order mark, as one pingouin csv
PADDED = (
    '\ufeffgroup, recovered, scenario\nNN        ,0        ,Nagoya    \n'
    'NN        ,NA       ,Nagoya    \nPP        ,1        ,Tokyo     \n'
)
APNEA = 'Scorer\tSubject\ttarget\n1\t1\t3.0\n2\t1\t2.5\n1\t2\t4.0\n2\t2\t3.5\n'
SCHOOLS_TXT = 'Estimates of a coaching effect in eight schools.\n'  # describes schools.dat
# a banner of `#` lines above a whitespace-aligned table, as Diggle's course files
CD4 = '#\n# CD4 counts by subject\n#\n   time   cd4  id\n -0.7   548  1\n  0.2   657  1\n -2.7   464  2\n'
# the Bristol CMM layout: fixed-width columns, declared by the frame from the `.ASC` sheet
PUPILS_DAT = ' 1101 7\n 1102 9\n 2201 8\n'  # school 2-3, class 4, pupil 5, score 6-7
PARTNERS = '1 16 0\n1 17 1\n2 20 0\n'  # whitespace, no header; names declared by the frame
# R's write.table output, as ARM's ideo2.dat: every string quoted, a state name with a space,
# and row names, so the header is one field short of the rows
IDEOLOGY = '"state" "score"\n"1" "NEW HAM" 0.24\n"2" "NEW HAM" 0.34\n"3" "NEVADA" -0.25\n'


def excel() -> bytes:
    trials = pd.DataFrame({'arm': ['control', 'treated', 'control'], 'outcome': [0, 1, 1]})
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine='openpyxl') as writer:
        trials.to_excel(writer, index=False)
        writer.book.properties.created = EPOCH
    return dated_workbook(buffer)


def dated_workbook(buffer: io.BytesIO) -> bytes:
    # an .xlsx is a zip; openpyxl dates its members and the `modified` property at save time
    with zipfile.ZipFile(buffer) as workbook:
        members = {info.filename: workbook.read(info) for info in workbook.infolist()}
    modified = re.compile(rb'<dcterms:modified[^>]*>[^<]*</dcterms:modified>')
    stamp = (
        f'<dcterms:modified xsi:type="dcterms:W3CDTF">{EPOCH:%Y-%m-%dT%H:%M:%SZ}</dcterms:modified>'
    )
    members['docProps/core.xml'] = modified.sub(stamp.encode(), members['docProps/core.xml'])
    dated = io.BytesIO()
    write_zip(dated, members)
    return dated.getvalue()


def workbook() -> bytes:
    """One workbook of several data sheets with a `Contents` sheet describing them, as
    Snijders & Bosker's companion."""
    contents = pd.DataFrame({'sheet': ['03A', '03B'], 'data': ['schools', 'pupils']})
    schools = pd.DataFrame({'school': [1, 2], ' size': [300, 450]})  # a padded name, as Goldstein's
    pupils = pd.DataFrame({'school': [1, 1, 2], 'score': [10, 12, 8]})
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine='openpyxl') as writer:
        contents.to_excel(writer, sheet_name='Contents', index=False, header=False)
        schools.to_excel(writer, sheet_name='03A', index=False)
        pupils.to_excel(writer, sheet_name='03B', index=False)
        writer.book.properties.created = EPOCH
    return dated_workbook(buffer)


def spss() -> bytes:
    """An SPSS file with variable labels and value labels, as Hox's companion ships; one
    column's labels name only its extremes."""
    classes = pd.DataFrame(
        {'class': [1, 1, 2], 'sex': [0, 1, 1], 'ses': [1, 3, 5], 'popular': [5.0, 6.5, 4.0]}
    )
    labels = {'class': 'Class id', 'sex': 'Pupil sex', 'ses': 'SES', 'popular': 'Popularity score'}
    # `ses` labels only its extremes, as Hox's files do: it stays a number
    values = {'sex': {0: 'boy', 1: 'girl'}, 'ses': {1: 'lowest', 5: 'highest'}}
    file = FIXTURES / 'popular.sav'
    pyreadstat.write_sav(
        classes, file, file_label='Pupils', column_labels=labels, variable_value_labels=values
    )
    data = bytearray(file.read_bytes())
    file.unlink()
    # the header record's creation date (9 bytes) and time (8 bytes) at offset 92: fixed
    data[92:109] = b'01 Jan 2600:00:00'
    return bytes(data)


def records() -> bytes:
    visits = pd.DataFrame({'id': [1, 2, 3, 4], 'visits': [3, 1, 4, 2]})
    return visits.to_json(orient='records').encode()


def stata() -> bytes:
    hospital = pd.Categorical(['north', 'south', 'north', 'south'], categories=['north', 'south'])
    births = pd.DataFrame({'hospital': hospital, 'weight': [3.2, 2.9, 3.5, 3.1]})
    buffer = io.BytesIO()
    labels = {'hospital': 'Hospital of birth', 'weight': 'Birth weight (kg)'}
    births.to_stata(
        buffer, write_index=False, time_stamp=EPOCH, data_label='Births', variable_labels=labels
    )
    return buffer.getvalue()


def arrow() -> bytes:
    kb07 = pd.DataFrame({'subj': ['S1', 'S1', 'S2', 'S2'], 'rt': [500, 520, 610, 590]})
    buffer = io.BytesIO()
    pyarrow.feather.write_feather(pa.Table.from_pandas(kb07, preserve_index=False), buffer)
    return buffer.getvalue()


def parquet() -> bytes:
    """OpenML serves every dataset as parquet (`dataset_<id>.pq`)."""
    pupils = pd.DataFrame({'school': ['GP', 'GP', 'MS'], 'G3': [10, 12, 8]})
    buffer = io.BytesIO()
    pupils.to_parquet(buffer, index=False)
    return buffer.getvalue()


def gzipped(data: bytes) -> bytes:
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode='wb', mtime=EPOCH.timestamp()) as gz:
        gz.write(data)
    return buffer.getvalue()


def zipped(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    write_zip(buffer, files)
    return buffer.getvalue()


def write_zip(out: Path | io.BytesIO, files: dict[str, bytes]) -> None:
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            info = zipfile.ZipInfo(name, date_time=EPOCH.timetuple()[:6])
            archive.writestr(info, data)


def write_tarball(out: Path, files: dict[str, bytes]) -> None:
    gz = gzip.GzipFile(out, 'wb', mtime=EPOCH.timestamp())  # the gzip header dates the file too
    with gz, tarfile.open(fileobj=gz, mode='w') as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mtime = int(EPOCH.timestamp())
            archive.addfile(info, io.BytesIO(data))


if __name__ == '__main__':
    deposit = {
        'deposit/.gitattributes': b'* text=auto\n',  # a dotfile is no documentation
        'deposit/codebook.txt': CODEBOOK.encode(),
        'deposit/data/schools.csv': SCHOOLS.encode(),
    }
    write_zip(FIXTURES / 'deposit.zip', deposit)
    wide = {
        'wide/bdi.csv': BDI.encode(),
        'wide/dyads.csv': DYADS.encode(),
        'wide/coded.csv': CODED.encode(),
    }
    write_zip(FIXTURES / 'wide.zip', wide)
    example = {
        'example-c0ffee1/README.md': README.encode(),
        'example-c0ffee1/.gitattributes': b'* text=auto\n',  # no documentation
        'example-c0ffee1/data/README.md': DATA_README.encode(),
        'example-c0ffee1/data/radon.csv': RADON.encode(),
        'example-c0ffee1/formats/trials.xlsx': excel(),
        'example-c0ffee1/formats/visits.json': records(),
        'example-c0ffee1/formats/births.dta': stata(),
        'example-c0ffee1/formats/schools.dat': SCHOOLS_DAT.encode(),
        'example-c0ffee1/formats/schools.txt': SCHOOLS_TXT.encode(),  # describes schools.dat
        'example-c0ffee1/formats/cd4.txt': CD4.encode(),
        'example-c0ffee1/formats/pupils.dat': PUPILS_DAT.encode(),
        'example-c0ffee1/formats/partners.txt': PARTNERS.encode(),
        'example-c0ffee1/formats/ideology.dat': IDEOLOGY.encode(),
        'example-c0ffee1/formats/chapters.xlsx': workbook(),
        'example-c0ffee1/formats/popular.sav': spss(),
        'example-c0ffee1/formats/degrees.csv': DEGREES,
        'example-c0ffee1/formats/notes.csv': NOTES,
        'example-c0ffee1/formats/padded.csv': PADDED.encode(),
        'example-c0ffee1/formats/Guber1999data.txt': b'a,b\n1,2\n',  # a data file, no documentation
        'example-c0ffee1/stan/data/radon.json': STAN.encode(),
        'example-c0ffee1/stan/data/radon.json.zip': zipped({'radon.json': STAN.encode()}),
        'example-c0ffee1/stan/data/meta.json': META.encode(),
        'example-c0ffee1/stan/data/radon.init.json': INIT.encode(),
        'example-c0ffee1/stan/info/radon.info.json': STAN_INFO.encode(),
    }
    write_tarball(FIXTURES / 'example-c0ffee1.tar.gz', example)
    (FIXTURES / 'schools').write_bytes(SCHOOLS.encode())
    (FIXTURES / 'dataset_42.pq').write_bytes(parquet())
    (FIXTURES / 'apnea.tsv.gz').write_bytes(gzipped(APNEA.encode()))
    write_tarball(FIXTURES / 'datasets.tar.gz', {'kb07.arrow': arrow()})
