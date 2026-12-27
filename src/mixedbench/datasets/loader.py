"""loader.py defines how a pinned source becomes typed tables and where it is cached.

A source is public data at one version:
a CRAN package, a GitHub repository at a revision, or a file at a URL with its sha256.
It is downloaded once into the cache and checked against its pin on every load, without R.
With a manifest, only the file holding an object is fetched and read, against its own sha256;
without one (the pipeline's merge), every data file of the source is enumerated.
The formats are readers.py's; the loader stacks a wide table by the stack a registry row
declares, reads the row's missing codes as missing and applies its column types.

pipeline:
---------
a pinned Source
-> the download from the first URL that answers (verified)     _urls, _download
-> its tree (the source's files on disk)                       tree
-> the files holding data                                      _fetch_file | _files
-> every object of those files as a table (by name)            _read_file
-> one object, a wide one stacked, as a typed table            load, _stacked, _uncoded
"""

from __future__ import annotations

import hashlib
import ssl
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import quote, urlparse

import certifi
import numpy as np
import pandas as pd
from mixedbench.datasets import readers

# =====================================================================================
# where sources are fetched
# =====================================================================================
# the hosts behind every pin and the default fetch.
CRAN = 'https://cloud.r-project.org/src/contrib'
R_SOURCES = 'https://cloud.r-project.org/src/base'
ARCHIVES = ('.zip', '.tar.gz')
TRIES = 5  # of a download that a burst limit, server error, stall, reset or other bytes failed
WAIT = 10  # seconds between tries, unless the server names its own
# Mozilla's roots (certifi's) on every operating system,
# and the intermediate certificates a server leaves out of its chain
TLS = ssl.create_default_context(cafile=certifi.where())
TLS.load_verify_locations(Path(__file__).parent / 'intermediates.pem')


def fetch(url: str) -> bytes | None:
    """Returns the URL's bytes, or None where the server has no such file.
    A burst limit, a server error, a stall or a reset is tried again, up to TRIES times."""
    req = urllib.request.Request(url, headers={'User-Agent': 'mixedbench'})
    for attempt in range(TRIES):
        last = attempt == TRIES - 1
        try:
            with urllib.request.urlopen(req, timeout=120, context=TLS) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (401, 404):
                return None
            # a burst limit (429, or OSF's 403) or a server error passes,
            # e.g. Cloudflare's 522 for a slow origin
            passing = e.code in (403, 429) or e.code >= 500
            if not passing or last:
                raise
            time.sleep(int(e.headers.get('Retry-After', WAIT)))
        except (TimeoutError, ConnectionResetError, urllib.error.URLError) as e:
            # OSF stalls a read in a burst, UCLA's host its answer (which urlopen wraps in a
            # URLError), and a host may reset the connection before its answer
            cause = e.reason if isinstance(e, urllib.error.URLError) else e
            passing = isinstance(cause, (TimeoutError, ConnectionResetError))
            if not passing or last:
                raise
            time.sleep(WAIT)


# =====================================================================================
# sources and objects
# =====================================================================================
# what the registry pins, what the loader finds in it,
# and the column types and missing codes a row declares.
ColumnType = Literal['categorical', 'ordered', 'continuous']
Levels = tuple[str, ...]  # an ordered column's declared levels, lowest first
Codes = tuple[str, ...]  # the values a column writes where a measurement is missing


@dataclass(frozen=True)
class Stack:
    """A wide table's long form, the fields named after the arguments of R's
    `stats::reshape(direction = 'long')`."""

    varying: dict[str, tuple[str, ...]]  # each measure's columns, in occasion order
    timevar: str  # the occasion column
    times: tuple[str, ...]  # its value per position
    idvar: str  # the unit column; one the table lacks numbers its rows


@dataclass(frozen=True)
class Source:
    kind: Literal['cran', 'git', 'url']
    name: str  # CRAN package ('datasets' is base R's), GitHub repository URL, or URL of a file
    pin: str  # CRAN or R version, git revision, or the file's sha256
    checksum: str | None = None  # sha256 of the download (a url's pin); None skips the check
    path: str | None = None  # git, url: file or folder inside the tree; None -> all of it
    file: str | None = None  # url: the download's file name where the URL's path has none
    layout: tuple[str, ...] | None = None  # url: the columns of a headerless text file
    mirror: str | None = None  # url: the package's copy where the host refuses


@dataclass(frozen=True)
class DataObject:
    name: str  # the R object, or the file's path inside the source
    file: str  # relative to the source tree
    n_rows: int | None  # None: the object is no table (a model fit, a list, a time series)
    n_cols: int | None
    reader: readers.Reader  # the file's route: pyreadr, rdata, pandas or the deparse reader


@dataclass(frozen=True)
class ManifestRow:
    file: str  # the object's file, relative to the source tree
    sha256: str  # of that file


Manifest = Mapping[tuple[Source, str], ManifestRow]  # (source, object name) -> its file


# =====================================================================================
# loader class
# =====================================================================================
class Loader:
    """Typed tables from pinned sources, cached under one folder."""

    def __init__(
        self,
        cache: Path,
        fetch: Callable[[str], bytes | None] = fetch,
        manifest: Manifest | None = None,
    ):
        self.cache = Path(cache)
        self.fetch = fetch
        self.manifest = manifest
        self._tables: dict[Source, dict[str, tuple[DataObject, pd.DataFrame | None]]] = {}
        self._verified: set[tuple[Path, str]] = set()  # (file, checksum) pairs that matched

    # ------------------------------------------------------------------------------------------
    # url -> archive -> tree
    # ------------------------------------------------------------------------------------------

    def tree(self, source: Source) -> Path:
        """The source's files, extracted once:
        a CRAN package, a repository at a revision, or what a URL serves."""
        dir = self._dir(source)
        file = self._download(source)
        is_archive = file.name.lower().endswith(ARCHIVES)
        if not is_archive:
            return dir
        tree = dir / 'tree'
        if not tree.exists():
            self._extract(file, tree)
        entries = list(tree.iterdir())
        if len(entries) == 1 and entries[0].is_dir():  # a single top-level folder is layout
            tree = entries[0]
        if source.name == 'datasets':  # base R's, laid out in R's sources as a CRAN package is
            return tree / 'src/library/datasets'
        return tree

    def _dir(self, source: Source) -> Path:
        if source.kind == 'cran':
            return self.cache / 'cran' / f'{source.name}_{source.pin}'
        if source.kind == 'git':
            owner, repo = self._repo(source).split('/')
            return self.cache / 'git' / f'{owner}_{repo}_{source.pin}'
        return self.cache / 'url' / source.pin

    @staticmethod
    def _repo(source: Source) -> str:
        return source.name.removeprefix('https://github.com/')

    def _download(self, source: Source) -> Path:
        """The digest is checked on a cache hit too."""
        urls = self._urls(source)
        filename = source.file or Path(urlparse(urls[0]).path).name
        file = self._dir(source) / filename
        if not file.exists():
            self._write(file, self._fetch_checked(source, urls, source.checksum))
        self._verify(file, source.checksum)
        return file

    @staticmethod
    def _urls(source: Source) -> list[str]:
        """The download's URLs, in the order to try."""
        if source.name == 'datasets':  # base R's, in R's sources
            major = source.pin.split('.')[0]
            return [f'{R_SOURCES}/R-{major}/R-{source.pin}.tar.gz']
        if source.kind == 'cran':  # CRAN moves superseded versions to Archive/
            stem = f'{source.name}_{source.pin}'
            return [f'{CRAN}/{stem}.tar.gz', f'{CRAN}/Archive/{source.name}/{stem}.tar.gz']
        if source.kind == 'git':  # GitHub's archive of the tree at a revision
            return [f'{source.name}/archive/{source.pin}.tar.gz']
        if source.mirror is not None:  # asked after the host, which stays the source
            return [source.name, source.mirror]
        return [source.name]

    def _fetch_checked(self, source: Source, urls: list[str], checksum: str | None) -> bytes:
        """Checked before the cache holds it: a cached file is checked on every load,
        so one bad download would fail its source until the cache is deleted."""
        # a host serves other bytes now and then (highstat.com to a CI runner),
        # so a mismatch is asked again as `fetch` asks again after a 429
        for attempt in range(TRIES):
            if attempt > 0:
                time.sleep(WAIT)
            data = self._fetch_first(source, urls)
            if checksum is None:
                return data
            digest = hashlib.sha256(data).hexdigest()
            if digest == checksum:
                return data
        raise ValueError(
            f'{source.name} {source.pin}: {len(data)} bytes with checksum {digest}, '
            f'not the pinned {checksum}, beginning {data[:80]!r}'
        )

    def _fetch_first(self, source: Source, urls: list[str]) -> bytes:
        for url in urls:
            data = self.fetch(url)
            if data is not None:
                return data
        raise FileNotFoundError(f'{source.name} {source.pin}: not at {", ".join(urls)}')

    @staticmethod
    def _write(file: Path, data: bytes) -> None:
        """Writes beside `file`, then renames it into place:
        a concurrent load reads the whole file or none."""
        file.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=file.parent) as scratch:
            partial = Path(scratch) / file.name
            partial.write_bytes(data)
            partial.replace(file)

    def _verify(self, file: Path, checksum: str | None) -> None:
        """Once per file and loader: every manifest load passes through its source's download
        again."""
        if checksum is None or (file, checksum) in self._verified:
            return
        with file.open('rb') as f:
            digest = hashlib.file_digest(f, 'sha256').hexdigest()
        if digest != checksum:
            raise ValueError(f'{file} checksum {digest} differs from pinned {checksum}')
        self._verified.add((file, checksum))

    @staticmethod
    def _extract(archive: Path, tree: Path) -> None:
        """Extracts beside `tree`, then renames it into place:
        a concurrent load lists the whole tree or none."""
        with tempfile.TemporaryDirectory(dir=tree.parent) as scratch:
            partial = Path(scratch) / tree.name
            if archive.suffix.lower() == '.zip':
                with zipfile.ZipFile(archive) as z:
                    z.extractall(partial)
            else:
                with tarfile.open(archive) as t:
                    t.extractall(partial, filter='data')
            try:
                partial.rename(tree)
            except OSError:  # a non-empty tree is in place: another load renamed its copy first
                if not tree.exists():
                    raise

    # ------------------------------------------------------------------------------------------
    # tree -> files -> objects
    # ------------------------------------------------------------------------------------------

    def objects(self, source: Source) -> list[DataObject]:
        pairs = self._read(source).values()
        return [obj for obj, _ in pairs]

    def _read(self, source: Source) -> dict[str, tuple[DataObject, pd.DataFrame | None]]:
        """Parsed once per source: pyreadr is slow on factors,
        and a merge asks for a table several times."""
        if source not in self._tables:
            self._tables[source] = self._parse(source)
        return self._tables[source]

    def _parse(self, source: Source) -> dict[str, tuple[DataObject, pd.DataFrame | None]]:
        tree = self.tree(source)
        objects = {}
        for file in self._files(source, tree):
            label = file.relative_to(tree).as_posix()
            tables, reader = self._read_file(source, file, label)
            for name, table in tables.items():
                shape = (None, None)
                if table is not None:
                    shape = table.shape
                objects[name] = DataObject(name, label, *shape, reader), table
        return objects

    @staticmethod
    def _files(source: Source, tree: Path) -> list[Path]:
        cran = source.kind == 'cran'
        if cran:
            candidates = []
            if (tree / 'data').exists():  # a package may ship no data
                candidates = (tree / 'data').iterdir()
        else:
            root = tree / (source.path or '')
            candidates = [root]
            if root.is_dir():
                candidates = root.rglob('*')
        files = [f for f in candidates if f.is_file() and readers.is_data(f, cran=cran)]
        return sorted(files)

    @staticmethod
    def _read_file(
        source: Source, file: Path, label: str
    ) -> tuple[dict[str, pd.DataFrame | None], readers.Reader]:
        """Reads every object of one of the source's files, as the source's kind and layout say."""
        return readers.read(file, label, layout=source.layout, cran=source.kind == 'cran')

    # ------------------------------------------------------------------------------------------
    # name -> file -> typed table
    # ------------------------------------------------------------------------------------------

    def load(
        self,
        source: Source,
        name: str,
        types: Mapping[str, ColumnType | Levels] | None = None,
        stack: Stack | None = None,
        missing: Mapping[str, Codes] | None = None,
    ) -> pd.DataFrame:
        """The object's table, a wide one as its long form; `types` and `missing` name the
        long form's columns."""
        file, table = self._object(source, name)
        if table is None:
            raise ValueError(f'{source.name} {source.pin} {file}: {name!r} is no DataFrame')
        if stack is not None:
            table = self._stacked(table, stack)
        table = self._uncoded(table, missing or {})
        return self._declared(table, types or {})

    def _object(self, source: Source, name: str) -> tuple[str, pd.DataFrame | None]:
        if self.manifest is None:
            obj, table = self._read(source)[name]
            return obj.file, table
        row = self.manifest[source, name]
        file = self._fetch_file(source, row)
        self._verify(file, row.sha256)
        tables, _ = self._read_file(source, file, row.file)
        return row.file, tables[name]

    def _fetch_file(self, source: Source, row: ManifestRow) -> Path:
        """A git source's file comes alone from GitHub's raw URL,
        under `files/` so it never passes for an extracted `tree/`."""
        if source.kind != 'git':
            return self.tree(source) / row.file
        file = self._dir(source) / 'files' / row.file
        if not file.exists():
            revision = f'https://raw.githubusercontent.com/{self._repo(source)}/{source.pin}'
            url = f'{revision}/{quote(row.file)}'
            self._write(file, self._fetch_checked(source, [url], row.sha256))
        return file

    @staticmethod
    def _stacked(table: pd.DataFrame, stack: Stack) -> pd.DataFrame:
        """The long form as R's `reshape(direction = 'long')` lays it out: the constant columns
        in the table's order with their types, the occasion, the measures and a unit column the
        table lacks, each occasion's block of rows after the one before. A row with a missing
        measure stays."""
        varying = {column for columns in stack.varying.values() for column in columns}
        constant = [column for column in table.columns if column not in varying]
        long = pd.lreshape(table, stack.varying, dropna=False)
        # lreshape repeats a constant column through numpy, which drops a factor's levels
        long = long.astype(table[constant].dtypes.to_dict())
        times = pd.Series(list(stack.times))
        if pd.to_numeric(times, errors='coerce').notna().all():  # as a text file's column arrives
            times = readers.numbers(times)
        long[stack.timevar] = np.repeat(times.to_numpy(), len(table))
        columns = constant + [stack.timevar, *stack.varying]
        if stack.idvar not in table.columns:  # R's `ids`: the wide rows numbered from 1
            long[stack.idvar] = np.tile(np.arange(1, len(table) + 1), len(stack.times))
            columns.append(stack.idvar)
        return long[columns]

    @staticmethod
    def _uncoded(table: pd.DataFrame, missing: Mapping[str, Codes]) -> pd.DataFrame:
        """The table with each declared missing code read as missing: a code is a number in a
        column of numbers and text in any other, and no level of a factor any more."""
        uncoded = table.copy(deep=False)  # the columns are replaced, never written into
        for column, codes in missing.items():
            values = table[column]
            if pd.api.types.is_numeric_dtype(values):
                codes = [float(code) for code in codes]
            if isinstance(values.dtype, pd.CategoricalDtype):
                # the other levels stay in their order, which `remove_categories` would sort
                levels = [level for level in values.cat.categories if level not in codes]
                uncoded[column] = values.cat.set_categories(levels)
            else:
                uncoded[column] = values.mask(values.isin(codes))
        return uncoded

    @staticmethod
    def _declared(table: pd.DataFrame, types: Mapping[str, ColumnType | Levels]) -> pd.DataFrame:
        """The table with what a format cannot carry: column types for text and Excel,
        the order pyreadr drops from an R factor, the level order of a text column."""
        # replaced by item assignment, since `DataFrame.assign` takes no column named `self`
        declared = table.copy(deep=False)
        for column, kind in types.items():
            if kind == 'continuous':
                declared[column] = readers.numbers(table[column])
            elif isinstance(kind, tuple):  # a declared order
                # the cast would turn a value outside the declared levels missing
                undeclared = sorted(set(table[column].dropna()) - set(kind))
                if undeclared:
                    raise ValueError(f'{column} holds {undeclared} outside its declared levels')
                dtype = pd.CategoricalDtype(kind, ordered=True)
                declared[column] = table[column].astype(dtype)
            else:  # a categorical keeps its levels under a CategoricalDtype without categories
                dtype = pd.CategoricalDtype(ordered=kind == 'ordered')
                declared[column] = table[column].astype(dtype)
        return declared
