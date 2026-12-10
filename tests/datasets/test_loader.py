"""The loader at its seams: `objects` enumerates a source, `load` returns one typed table, `tree`
is the source's extracted files, and the module's `fetch` is the default download.

A `Server` serves the fixtures from memory, so the tests never touch the network: a CRAN-shaped
tarball (`fixture_1.0.tar.gz`, built by `make_fixture.R`), and the url and git downloads
`make_fixtures.py` builds (a deposit zip, a GitHub archive, single files as the repositories
serve them).
"""

from __future__ import annotations

import hashlib
import io
import tarfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest
from mixedbench import registry
from mixedbench.datasets import DataObject, Loader, ManifestRow, Source, Stack, fetch


def tar_member(archive: bytes, name: str) -> bytes:
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        return tar.extractfile(name).read()


FIXTURES = Path(__file__).parent / 'fixtures'
TARBALL = (FIXTURES / 'fixture_1.0.tar.gz').read_bytes()
CURRENT = 'https://cloud.r-project.org/src/contrib/fixture_1.0.tar.gz'
ARCHIVE = 'https://cloud.r-project.org/src/contrib/Archive/fixture/fixture_1.0.tar.gz'
FIXTURE = Source(kind='cran', name='fixture', pin='1.0')
OBJECTS = {'growth', 'pets', 'plots', 'scores', 'trials', 'visits', 'wide'}

DEPOSIT = (FIXTURES / 'deposit.zip').read_bytes()
DEPOSIT_URL = 'https://example.org/deposit.zip'
WIDE = (FIXTURES / 'wide.zip').read_bytes()
WIDE_URL = 'https://example.org/wide.zip'
EXAMPLE = (FIXTURES / 'example-c0ffee1.tar.gz').read_bytes()
EXAMPLE_REPO = 'https://github.com/acme/example'
EXAMPLE_ARCHIVE = 'https://github.com/acme/example/archive/c0ffee1.tar.gz'
EXAMPLE_GIT = Source(kind='git', name=EXAMPLE_REPO, pin='c0ffee1', path='data')
RADON = tar_member(EXAMPLE, 'example-c0ffee1/data/radon.csv')
RADON_URL = 'https://raw.githubusercontent.com/acme/example/c0ffee1/data/radon.csv'
SCHOOLS = (FIXTURES / 'schools').read_bytes()  # a csv figshare serves without a suffix
SCHOOLS_URL = 'https://ndownloader.example.org/files/123'
DATASETS = (FIXTURES / 'datasets.tar.gz').read_bytes()  # Arrow files, as MixedModels.jl ships
DATASETS_URL = 'https://osf.io/abcde/download?version=9'

BASE = Source(kind='cran', name='datasets', pin='4.6.1')
BASE_URL = 'https://cloud.r-project.org/src/base/R-4/R-4.6.1.tar.gz'
SLEEP_R = b'sleep <- data.frame(extra = c(0.7, -1.6, 3.4, 0.8), group = gl(2, 2))\n'


class Server:
    """Answers the URLs it holds and None to any other, recording every URL asked."""

    def __init__(self, files: dict[str, bytes]) -> None:
        self.files = files
        self.asked: list[str] = []

    def __call__(self, url: str) -> bytes | None:
        self.asked.append(url)
        return self.files.get(url)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def url_source(url: str, data: bytes, **keys: str) -> Source:
    """A url source as `registry.sources()` reads one: the file's sha256 is pin and checksum."""
    return Source(kind='url', name=url, pin=sha(data), checksum=sha(data), **keys)


def manifest_row(file: str, data: bytes) -> ManifestRow:
    return ManifestRow(file, sha(data))


def tarball(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w:gz') as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def objects_by_name(loader: Loader, source: Source) -> dict[str, DataObject]:
    return {o.name: o for o in loader.objects(source)}


def census(obj: DataObject) -> tuple[str, str, int | None, int | None]:
    return (obj.file, obj.reader, obj.n_rows, obj.n_cols)


# ==============================================================================================
# CRAN sources
# ==============================================================================================


def test_objects_lists_every_data_object_with_its_file_reader_and_counts(tmp_path):
    """The census denominator: what pyreadr, pandas and the deparse reader read, an R file
    only rdata reads (#9), and one pyreadr cannot frame (a matrix column, gamlss.data's aep)
    without counts rather than failing the source."""
    loader = Loader(tmp_path, fetch=Server({CURRENT: TARBALL}))
    objects = objects_by_name(loader, FIXTURE)
    assert set(objects) == OBJECTS
    assert census(objects['pets']) == ('data/pets.rda', 'pyreadr', 6, 3)
    assert census(objects['scores']) == ('data/scores.rds', 'pyreadr', 4, 2)
    assert census(objects['trials']) == ('data/trials.csv', 'pandas', 5, 2)
    assert census(objects['plots']) == ('data/plots.txt', 'pandas', 4, 4)
    assert census(objects['growth']) == ('data/growth.R', 'deparse', 8, 7)
    assert census(objects['visits']) == ('data/visits.rda', 'rdata', 3, 2)
    assert census(objects['wide']) == ('data/wide.rda', 'pyreadr', None, None)


def test_a_package_without_a_data_folder_has_no_objects(tmp_path):
    """GLMMadaptive ships no data; the census lists nothing for it instead of failing."""
    nodata = tarball({'nodata/DESCRIPTION': b'Package: nodata\n'})
    url = 'https://cloud.r-project.org/src/contrib/nodata_0.1.tar.gz'
    loader = Loader(tmp_path, fetch=Server({url: nodata}))
    assert loader.objects(Source(kind='cran', name='nodata', pin='0.1')) == []


def test_the_tree_is_the_package_below_the_tarballs_top_level_folder(tmp_path):
    """What the survey reads beside the data (the DESCRIPTION's license, man/'s help pages)
    sits in the tree, the archive's single top-level folder dropped as layout."""
    tree = Loader(tmp_path, fetch=Server({CURRENT: TARBALL})).tree(FIXTURE)
    assert (tree / 'DESCRIPTION').is_file()
    assert (tree / 'man' / 'pets.Rd').is_file()


def test_a_declared_ordered_column_keeps_its_levels_and_becomes_ordered(tmp_path):
    """pyreadr cannot tell an ordered factor from a plain one, so the registry declares it:
    an R factor keeps its level order, a plain column gets sorted levels."""
    loader = Loader(tmp_path, fetch=Server({CURRENT: TARBALL}))
    scores = loader.load(FIXTURE, 'scores', types={'grade': 'ordered'})
    assert scores['grade'].dtype.ordered
    assert list(scores['grade'].cat.categories) == ['low', 'mid', 'high']
    pets = loader.load(FIXTURE, 'pets', types={'age': 'ordered'})
    assert pets['age'].dtype.ordered
    assert list(pets['age'].cat.categories) == sorted(set(pets['age']))


def test_archive_url_is_tried_after_a_miss(tmp_path):
    """CRAN moves a superseded version to `Archive/`; a pinned source must stay loadable, and
    a version at neither location must fail loudly rather than silently yield nothing."""
    server = Server({ARCHIVE: TARBALL})
    assert set(objects_by_name(Loader(tmp_path, fetch=server), FIXTURE)) == OBJECTS
    assert server.asked == [CURRENT, ARCHIVE]
    offline = Loader(tmp_path / 'empty', fetch=Server({}))
    with pytest.raises(FileNotFoundError, match='fixture 1.0'):
        offline.objects(FIXTURE)


def test_checksum_mismatch_is_refused(tmp_path):
    """The second call hits the cache, so the check must run on cache hits too."""
    good = Source(kind='cran', name='fixture', pin='1.0', checksum=sha(TARBALL))
    bad = Source(kind='cran', name='fixture', pin='1.0', checksum='0' * 64)
    loader = Loader(tmp_path, fetch=Server({CURRENT: TARBALL}))
    assert len(loader.objects(good)) == 7
    with pytest.raises(ValueError, match='checksum'):
        loader.objects(bad)


def test_a_download_that_misses_its_pin_stays_out_of_the_cache(tmp_path, monkeypatch):
    """A file in the cache is checked on every load, so a bot check served once in its place
    would fail the source until the cache is deleted. The error shows what came back."""

    def sleep(seconds):
        pass

    monkeypatch.setattr(time, 'sleep', sleep)
    schools = url_source(SCHOOLS_URL, SCHOOLS, file='schools.csv')
    check = Server({SCHOOLS_URL: b'<html>bot check</html>'})
    with pytest.raises(ValueError, match='bot check'):
        Loader(tmp_path, fetch=check).load(schools, 'schools.csv')
    table = Loader(tmp_path, fetch=Server({SCHOOLS_URL: SCHOOLS})).load(schools, 'schools.csv')
    assert list(table['school']) == ['A', 'B', 'A', 'C', 'B']


def test_a_download_that_misses_its_pin_is_fetched_again(tmp_path, monkeypatch):
    """highstat.com served the Ubuntu runner other bytes for zuur_zim in 2 of 5 runs and the
    pinned zip to the next request, so a mismatch is asked again before the load fails."""
    answers = [b'<html>bot check</html>', SCHOOLS]
    asked = []

    def fetch(url):
        asked.append(url)
        return answers.pop(0)

    def sleep(seconds):
        pass

    monkeypatch.setattr(time, 'sleep', sleep)
    schools = url_source(SCHOOLS_URL, SCHOOLS, file='schools.csv')
    table = Loader(tmp_path, fetch=fetch).load(schools, 'schools.csv')
    assert list(table['school']) == ['A', 'B', 'A', 'C', 'B']
    assert asked == [SCHOOLS_URL, SCHOOLS_URL]


def test_one_loader_checks_each_file_against_its_digest_once(tmp_path, monkeypatch):
    """Every manifest load passes through the source's archive; hashing a 225 MB deposit again
    for each of its objects would dominate a run, so a loader checks a file once."""
    hashed = []
    digest = hashlib.file_digest

    def counting(file, name):
        hashed.append(Path(file.name).name)
        return digest(file, name)

    monkeypatch.setattr(hashlib, 'file_digest', counting)
    pinned = Source(kind='cran', name='fixture', pin='1.0', checksum=sha(TARBALL))
    pets = tar_member(TARBALL, 'fixture/data/pets.rda')
    manifest = {(pinned, 'pets'): manifest_row('data/pets.rda', pets)}
    loader = Loader(tmp_path, fetch=Server({CURRENT: TARBALL}), manifest=manifest)
    loader.load(pinned, 'pets')
    loader.load(pinned, 'pets')
    assert hashed == ['fixture_1.0.tar.gz', 'pets.rda']


def test_an_extraction_cut_short_leaves_no_tree_for_the_next_load(tmp_path):
    """Cluster tasks share one cache, and a task that listed a tree another was still extracting
    missed objects. A tree appears whole or not at all, so the next load fails the same way,
    and no partial copy stays in the cache."""
    cut = Server({CURRENT: TARBALL[: len(TARBALL) // 2]})
    with pytest.raises(EOFError):
        Loader(tmp_path, fetch=cut).objects(FIXTURE)

    with pytest.raises(EOFError):
        Loader(tmp_path, fetch=cut).objects(FIXTURE)
    cached = [path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob('*')]
    assert sorted(cached) == ['cran', 'cran/fixture_1.0', 'cran/fixture_1.0/fixture_1.0.tar.gz']


def test_second_loader_over_the_same_cache_fetches_nothing(tmp_path):
    """The cache lives on disk, not in the instance: a new process must not download again."""
    server = Server({CURRENT: TARBALL})
    Loader(tmp_path, fetch=server).load(FIXTURE, 'pets')
    Loader(tmp_path, fetch=server).load(FIXTURE, 'pets')
    assert server.asked == [CURRENT]


def test_base_r_datasets_come_from_rs_source_tarball_without_r(tmp_path):
    """Base R's `datasets` is a package inside R's source tarball, laid out as a CRAN package:
    its data/*.R files load through the deparse reader, a time series among them is listed
    without a table, its man/ holds the help pages, and its manifest file loads like any
    other (ADR 0003)."""
    sources = tarball({
        'R-4.6.1/src/library/datasets/data/sleep.R': SLEEP_R,
        'R-4.6.1/src/library/datasets/data/lynx.R': b'lynx <- stats::ts(c(269, 321))\n',
        'R-4.6.1/src/library/datasets/man/sleep.Rd': b'\\name{sleep}\n\\alias{sleep}\n',
        'R-4.6.1/src/library/stats/DESCRIPTION.in': b'Package: stats\n',
    })  # fmt: skip
    loader = Loader(tmp_path, fetch=Server({BASE_URL: sources}))
    objects = objects_by_name(loader, BASE)
    assert census(objects['sleep']) == ('data/sleep.R', 'deparse', 4, 2)
    assert census(objects['lynx']) == ('data/lynx.R', 'deparse', None, None)
    assert list(loader.load(BASE, 'sleep')['group'].cat.categories) == ['1', '2']
    assert (loader.tree(BASE) / 'man' / 'sleep.Rd').is_file()
    manifest = {(BASE, 'sleep'): manifest_row('data/sleep.R', SLEEP_R)}
    alone = Loader(tmp_path, fetch=Server({}), manifest=manifest)
    assert alone.load(BASE, 'sleep').shape == (4, 2)


@pytest.mark.network
def test_the_pinned_r_source_tarball_holds_base_rs_data(tmp_path):
    """The pin in sources.yaml: R 4.6.1's tarball, checksummed, with ChickWeight and sleep."""
    base = registry.sources()['datasets']
    loader = Loader(tmp_path)
    objects = objects_by_name(loader, base)
    assert (objects['ChickWeight'].n_rows, objects['ChickWeight'].n_cols) == (578, 4)
    assert loader.load(base, 'sleep').shape == (20, 3)


# ==============================================================================================
# url and git sources (m3#16)
# ==============================================================================================


def test_a_deposit_zips_objects_are_named_by_their_path_inside_it(tmp_path):
    """A data deposit: the `.csv` is the object, named by its path inside the zip, whose single
    top-level folder is layout, not content; the codebook beside it is in the tree, no object."""
    deposit = url_source(DEPOSIT_URL, DEPOSIT)
    loader = Loader(tmp_path, fetch=Server({DEPOSIT_URL: DEPOSIT}))
    objects = objects_by_name(loader, deposit)
    assert set(objects) == {'data/schools.csv'}
    assert census(objects['data/schools.csv']) == ('data/schools.csv', 'pandas', 5, 3)
    table = loader.load(deposit, 'data/schools.csv')
    assert list(table['score']) == [10.5, 12.0, 9.5, 15.0, 11.0]
    assert (loader.tree(deposit) / 'codebook.txt').is_file()


def test_declared_column_types_are_applied(tmp_path):
    """Delimited text carries no types, so the registry row declares them: a declared
    categorical arrives as a categorical with sorted levels (R's `factor()` default), a declared
    continuous stays numeric, an undeclared numeric column is left as pandas read it."""
    deposit = url_source(DEPOSIT_URL, DEPOSIT)
    loader = Loader(tmp_path, fetch=Server({DEPOSIT_URL: DEPOSIT}))
    declared = {'school': 'categorical', 'score': 'continuous'}
    table = loader.load(deposit, 'data/schools.csv', types=declared)
    assert list(table['school'].cat.categories) == ['A', 'B', 'C']
    assert list(table['school']) == ['A', 'B', 'A', 'C', 'B']
    assert table['score'].dtype.kind == 'f'
    assert table['size'].dtype.kind == 'i'


def test_a_declared_order_becomes_the_columns_level_order(tmp_path):
    """A text column's levels sort alphabetically unless its row declares their order (#167),
    and the contract codes an ordinal response in the loaded order."""
    deposit = url_source(DEPOSIT_URL, DEPOSIT)
    loader = Loader(tmp_path, fetch=Server({DEPOSIT_URL: DEPOSIT}))
    table = loader.load(deposit, 'data/schools.csv', types={'school': ('C', 'A', 'B')})
    assert table['school'].dtype.ordered
    assert list(table['school'].cat.categories) == ['C', 'A', 'B']
    assert list(table['school']) == ['A', 'B', 'A', 'C', 'B']


def test_a_value_outside_the_declared_order_raises(tmp_path):
    """The cast to the declared levels would turn an undeclared value missing, and the problem
    drop its rows unseen; a typo in the order or a level the source adds stops the load."""
    deposit = url_source(DEPOSIT_URL, DEPOSIT)
    loader = Loader(tmp_path, fetch=Server({DEPOSIT_URL: DEPOSIT}))
    with pytest.raises(ValueError, match=r"school holds \['C'\] outside its declared levels"):
        loader.load(deposit, 'data/schools.csv', types={'school': ('A', 'B')})


def test_a_stack_makes_the_long_form_one_row_per_unit_and_occasion(tmp_path):
    """A wide table's row declares its stack (ADR 0007) and the loader returns the long form as
    R's `reshape(direction = 'long')` lays it out: the constant columns, the occasion, then the
    measures, each occasion's block of rows after the one before. A missing measure keeps its
    row, for the contract to drop; an occasion whose values are numbers arrives numeric."""
    wide = url_source(WIDE_URL, WIDE)
    loader = Loader(tmp_path, fetch=Server({WIDE_URL: WIDE}))
    stack = Stack(
        varying={'bdi': ('bdi.2m', 'bdi.4m'), 'wt': ('wt2', 'wt4')},
        timevar='time',
        times=('2', '4'),
        idvar='subject',
    )
    table = loader.load(wide, 'bdi.csv', stack=stack)
    assert list(table.columns) == ['subject', 'treatment', 'bdi.pre', 'time', 'bdi', 'wt']
    assert list(table['subject']) == ['s1', 's2', 's3', 's1', 's2', 's3']
    assert list(table['time']) == [2, 2, 2, 4, 4, 4]
    assert list(table['bdi'].fillna(-1)) == [2, 16, 20, -1, 24, 19]
    assert list(table['wt']) == [60, 70, 80, 61, 72, 79]


def test_a_column_may_sit_in_two_measures_and_a_new_unit_column_numbers_the_rows(tmp_path):
    """A dyad's two ids swap between its directions, so each id column is the actor in one
    measure and the partner in the other; a unit column the table lacks numbers its rows, as
    R's `ids` does, and comes last."""
    wide = url_source(WIDE_URL, WIDE)
    loader = Loader(tmp_path, fetch=Server({WIDE_URL: WIDE}))
    stack = Stack(
        varying={'actor': ('a', 'b'), 'partner': ('b', 'a'), 'gift': ('gift_ab', 'gift_ba')},
        timevar='direction',
        times=('ab', 'ba'),
        idvar='dyad',
    )
    table = loader.load(wide, 'dyads.csv', stack=stack)
    assert list(table.columns) == ['pair', 'direction', 'actor', 'partner', 'gift', 'dyad']
    assert list(table['actor']) == ['x', 'y', 'y', 'z']
    assert list(table['partner']) == ['y', 'z', 'x', 'y']
    assert list(table['gift']) == [1, 2, 3, 4]
    assert list(table['direction']) == ['ab', 'ab', 'ba', 'ba']
    assert list(table['dyad']) == [1, 2, 1, 2]


def test_a_factor_outside_the_measures_keeps_its_levels_in_their_order(tmp_path):
    """R's `reshape` copies the columns outside the measures as they are, so a factor's first
    level, the reference of its contrasts, stays the wide table's: HSAUR3's BtheB had lost TAU
    as the first level of its treatment."""
    loader = Loader(tmp_path, fetch=Server({CURRENT: TARBALL}))
    stack = Stack(
        varying={'value': ('age', 'weight')},
        timevar='trait',
        times=('age', 'weight'),
        idvar='pet',
    )
    pets = loader.load(FIXTURE, 'pets', stack=stack)
    assert list(pets['species'].cat.categories) == ['dog', 'cat', 'fish', 'bird']


def test_declared_types_name_the_long_forms_columns(tmp_path):
    """`types` is read after the stack: a row declares the occasion column categorical, a
    column the wide table never had."""
    wide = url_source(WIDE_URL, WIDE)
    loader = Loader(tmp_path, fetch=Server({WIDE_URL: WIDE}))
    stack = Stack(varying={'bdi': ('bdi.2m', 'bdi.4m')}, timevar='time', times=('2', '4'), idvar='subject')  # fmt: skip
    table = loader.load(wide, 'bdi.csv', stack=stack, types={'time': 'categorical'})
    assert list(table['time'].cat.categories) == [2, 4]


def test_a_declared_missing_code_reads_as_missing_in_its_column_alone(tmp_path):
    """A source may write a missing value as an ordinary one, which the row declares per column
    (#210): rabe_hesketh's postnatal.dta holds -9 in its depression scores. The same value in
    a column that declares no code stays a measurement, here a change score of -9."""
    wide = url_source(WIDE_URL, WIDE)
    loader = Loader(tmp_path, fetch=Server({WIDE_URL: WIDE}))
    missing = {'pre': ('-9',), 'dep1': ('-9',), 'dep2': ('-9',)}
    table = loader.load(wide, 'coded.csv', missing=missing)
    assert table['pre'].isna().tolist() == [False, True, False]
    assert table['dep1'].isna().tolist() == [False, False, True]
    assert table['dep2'].isna().tolist() == [True, False, False]
    assert list(table['change']) == [-9, 3, -1]


def test_a_declared_text_among_numbers_reads_as_missing_and_the_column_as_numbers(tmp_path):
    """uci_349's scores hold `?` where none was recorded, so the column arrives as text: the
    code is read as missing before the types, and the column declared continuous is numeric."""
    wide = url_source(WIDE_URL, WIDE)
    loader = Loader(tmp_path, fetch=Server({WIDE_URL: WIDE}))
    table = loader.load(wide, 'coded.csv', types={'score': 'continuous'}, missing={'score': ('?',)})
    assert table['score'].dtype.kind == 'f'
    assert list(table['score'].fillna(-1)) == [55, -1, 70]


def test_a_missing_code_names_the_long_forms_column(tmp_path):
    """`missing` is read after the stack, as `types` is: one entry for the measure stands for
    every occasion's column, as R2MLwiN's reading1 needs for its six reading scores."""
    wide = url_source(WIDE_URL, WIDE)
    loader = Loader(tmp_path, fetch=Server({WIDE_URL: WIDE}))
    stack = Stack(varying={'dep': ('dep1', 'dep2')}, timevar='visit', times=('1', '2'), idvar='subject')  # fmt: skip
    table = loader.load(wide, 'coded.csv', stack=stack, missing={'dep': ('-9',)})
    assert list(table['dep'].fillna(0)) == [10, 14, 0, 0, 11, 8]
    assert list(table['pre']) == [12, -9, 9, 12, -9, 9]


def test_a_missing_code_is_read_in_a_column_named_self(tmp_path):
    """leder_2020's ratings of oneself are a column `self`, a name a keyword argument of pandas'
    `assign` cannot carry."""
    wide = url_source(WIDE_URL, WIDE)
    loader = Loader(tmp_path, fetch=Server({WIDE_URL: WIDE}))
    table = loader.load(wide, 'coded.csv', missing={'self': ('-9',)})
    assert table['self'].isna().tolist() == [False, True, False]


def test_a_missing_code_among_a_factors_levels_is_no_level_any_more(tmp_path):
    """A survey file may keep a non-answer as a level of a factor (`dk/refused` in Pew's
    income): the declared code is read as missing and leaves the levels, which keep their
    order, so the contract codes no level without a row."""
    loader = Loader(tmp_path, fetch=Server({CURRENT: TARBALL}))
    pets = loader.load(FIXTURE, 'pets', missing={'species': ('fish',)})
    assert list(pets['species'].cat.categories) == ['dog', 'cat', 'bird']
    assert pets['species'].isna().sum() == 1


def test_git_source_is_fetched_as_an_archive_at_its_revision(tmp_path):
    """A repository pinned to a revision comes as GitHub's archive tarball of that revision, so
    one fetch serves every file and README; the pinned path narrows the objects to its folder."""
    loader = Loader(tmp_path, fetch=Server({EXAMPLE_ARCHIVE: EXAMPLE}))
    objects = objects_by_name(loader, EXAMPLE_GIT)
    assert set(objects) == {'data/radon.csv'}
    assert census(objects['data/radon.csv']) == ('data/radon.csv', 'pandas', 5, 3)


def test_url_without_a_suffix_is_saved_under_the_file_the_frame_names(tmp_path):
    """figshare and OSF serve a file from a URL whose path has no suffix, so the frame says
    what the download is (`file`); the object is named after it and read by that suffix."""
    schools = url_source(SCHOOLS_URL, SCHOOLS, file='schools.csv')
    loader = Loader(tmp_path, fetch=Server({SCHOOLS_URL: SCHOOLS}))
    assert set(objects_by_name(loader, schools)) == {'schools.csv'}
    table = loader.load(schools, 'schools.csv')
    assert list(table['school']) == ['A', 'B', 'A', 'C', 'B']


def test_arrow_files_in_a_tarball_from_a_suffixless_url_load(tmp_path):
    """MixedModels.jl ships its datasets as one OSF tarball of Arrow files; the frame names the
    download `datasets.tar.gz`, which is extracted, and each `.arrow` is an object."""
    datasets = url_source(DATASETS_URL, DATASETS, file='datasets.tar.gz')
    loader = Loader(tmp_path, fetch=Server({DATASETS_URL: DATASETS}))
    objects = objects_by_name(loader, datasets)
    assert set(objects) == {'kb07.arrow'}
    table = loader.load(datasets, 'kb07.arrow')
    assert list(table['subj']) == ['S1', 'S1', 'S2', 'S2']


def test_a_url_its_host_refuses_loads_from_its_mirror_under_the_same_pin(tmp_path):
    """Dryad refuses scripted downloads of CC0 data, so the package mirrors them (ADR 0003): the
    host is asked first, the mirror after, and the mirror's file must carry the pinned digest."""
    mirror = 'https://github.com/acme/mixedbench/releases/download/mirror-1/schools.csv'
    server = Server({mirror: SCHOOLS})
    schools = url_source(SCHOOLS_URL, SCHOOLS, file='schools.csv', mirror=mirror)
    table = Loader(tmp_path, fetch=server).load(schools, 'schools.csv')
    assert list(table['school']) == ['A', 'B', 'A', 'C', 'B']
    assert server.asked == [SCHOOLS_URL, mirror]


# ==============================================================================================
# lean fetch through the manifest (#4)
# ==============================================================================================


def test_a_git_object_is_fetched_alone_from_its_raw_url(tmp_path):
    """With the manifest, a git object is one file at the pinned revision, never the
    repository archive (pymc-examples is 1 GB for a few csv); the cache serves it after."""
    server = Server({RADON_URL: RADON, EXAMPLE_ARCHIVE: EXAMPLE})
    manifest = {(EXAMPLE_GIT, 'data/radon.csv'): manifest_row('data/radon.csv', RADON)}
    table = Loader(tmp_path, fetch=server, manifest=manifest).load(EXAMPLE_GIT, 'data/radon.csv')
    assert list(table['county']) == ['Anoka', 'Anoka', 'Clay', 'Clay', 'Clay']
    Loader(tmp_path, fetch=server, manifest=manifest).load(EXAMPLE_GIT, 'data/radon.csv')
    assert server.asked == [RADON_URL]


def test_a_git_file_name_with_spaces_is_quoted_in_its_raw_url(tmp_path):
    """ROS keeps `HDI/data/state vote and income, 68-00.dta`; a URL cannot carry the spaces."""
    quoted = 'https://raw.githubusercontent.com/acme/example/c0ffee1/data/radon%20by%20county.csv'
    row = manifest_row('data/radon by county.csv', RADON)
    manifest = {(EXAMPLE_GIT, 'data/radon by county.csv'): row}
    loader = Loader(tmp_path, fetch=Server({quoted: RADON}), manifest=manifest)
    assert len(loader.load(EXAMPLE_GIT, 'data/radon by county.csv')) == 5


def test_a_file_differing_from_its_manifest_checksum_is_refused(tmp_path):
    """A per-file fetch keeps the fetch-only guarantee only if every file is checked against
    the digest the package ships, on cache hits too, where a tampered file would sit."""
    server = Server({RADON_URL: RADON})
    good = {(EXAMPLE_GIT, 'data/radon.csv'): manifest_row('data/radon.csv', RADON)}
    bad = {(EXAMPLE_GIT, 'data/radon.csv'): ManifestRow('data/radon.csv', '0' * 64)}
    Loader(tmp_path, fetch=server, manifest=good).load(EXAMPLE_GIT, 'data/radon.csv')
    with pytest.raises(ValueError, match='checksum'):
        Loader(tmp_path, fetch=server, manifest=bad).load(EXAMPLE_GIT, 'data/radon.csv')


def test_a_cran_or_url_archive_object_loads_its_file_from_the_extracted_tree(tmp_path):
    """A CRAN tarball or a deposit zip comes whole (its digest is the pin) and is extracted
    whole, as on the enumerate path; the manifest's file is then checked and read alone."""
    pets = tar_member(TARBALL, 'fixture/data/pets.rda')
    deposit = url_source(DEPOSIT_URL, DEPOSIT)
    schools = zipfile.ZipFile(io.BytesIO(DEPOSIT)).read('deposit/data/schools.csv')
    manifest = {
        (FIXTURE, 'pets'): manifest_row('data/pets.rda', pets),
        (deposit, 'data/schools.csv'): manifest_row('data/schools.csv', schools),
    }
    server = Server({CURRENT: TARBALL, DEPOSIT_URL: DEPOSIT})
    loader = Loader(tmp_path, fetch=server, manifest=manifest)
    assert list(loader.load(FIXTURE, 'pets')['species'])[:3] == ['dog', 'cat', 'fish']
    assert list(loader.load(deposit, 'data/schools.csv')['score'])[:2] == [10.5, 12.0]


# ==============================================================================================
# the default fetch
# ==============================================================================================


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError('u', code, 'Error', {}, None)


@pytest.mark.parametrize(
    'errors',
    [
        pytest.param([_http_error(429)], id='osf_answers_a_burst_with_429'),
        pytest.param([_http_error(403)], id='osf_answers_a_burst_with_403'),
        pytest.param([TimeoutError('The read operation timed out')], id='osf_stalls_a_read'),
        pytest.param(
            [_http_error(522)] * 4, id='cloudflare_answers_522_while_stata_press_times_out'
        ),
    ],
)
def test_fetch_waits_and_retries_a_throttled_download(monkeypatch, errors):
    """The default fetch waits the `Retry-After` seconds, or ten, and tries again up to five
    times instead of failing the pull."""
    answers = [*errors, io.BytesIO(b'content')]

    def urlopen(req, timeout, context):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def sleep(seconds):
        pass

    monkeypatch.setattr(urllib.request, 'urlopen', urlopen)
    monkeypatch.setattr(time, 'sleep', sleep)
    assert fetch('https://www.stata-press.com/data/r18/union.dta') == b'content'


def test_fetch_takes_a_refusal_as_a_miss(monkeypatch):
    """Dryad answers 401 to a script; like a 404 the next location (the mirror) is asked."""

    def urlopen(req, timeout, context):
        raise urllib.error.HTTPError('u', 401, 'Unauthorized', {}, None)

    monkeypatch.setattr(urllib.request, 'urlopen', urlopen)
    assert fetch('https://datadryad.org/api/v2/files/1/download') is None


@pytest.mark.network
def test_a_server_that_sends_the_wrong_intermediate_certificate_is_verified():
    """Harvard's companion site for Fitzmaurice et al. sends InCommon's intermediate for a leaf
    Sectigo's OV R36 signed; macOS and Windows fetch the right one, OpenSSL does not, so the
    package ships it and the download is verified on every operating system."""
    fev1 = registry.sources()['fitzmaurice_fev1']
    assert sha(fetch(fev1.name)) == fev1.pin
