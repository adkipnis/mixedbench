"""The weekly fetch: every source a registry object loads from, fetched through the loader with
checksum verification, each failing source reported once by its label."""

from __future__ import annotations

import hashlib
import time

from mixedbench.datasets import Loader, ManifestRow, Source
from pipeline.fetch import find_failures

TABLE = b'group,y\na,1\nb,2\n'


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def url(label: str) -> str:
    return f'https://example.org/{label}.csv'


def url_source(label: str, checksum: str) -> Source:
    """A url source as `registry.sources()` reads one: the file's sha256 is pin and checksum."""
    return Source(kind='url', name=url(label), pin=checksum, checksum=checksum)


def skip_sleep(seconds: float) -> None:
    pass


def test_the_wrong_checksum_and_the_missing_source_are_reported_and_nothing_else(
    tmp_path, monkeypatch
):
    """The script's verdict: a served file whose digest differs from its pin and a file the
    host no longer has fail; a good source passes, and a pinned source no registry object
    loads from is never fetched, so its absence opens no issue. The loader's retries skip their
    waits."""
    monkeypatch.setattr(time, 'sleep', skip_sleep)
    sources = {
        'good': url_source('good', sha(TABLE)),
        'tampered': url_source('tampered', '0' * 64),
        'gone': url_source('gone', sha(TABLE)),
        'unused': url_source('unused', sha(TABLE)),
    }
    registered = ['good', 'tampered', 'gone']
    manifest = {}
    for label in registered:
        manifest[sources[label], f'{label}.csv'] = ManifestRow(f'{label}.csv', sha(TABLE))
    served = {url('good'): TABLE, url('tampered'): TABLE}
    failures = find_failures(sources, Loader(tmp_path, fetch=served.get, manifest=manifest))
    assert set(failures) == {'tampered', 'gone'}
    assert 'checksum' in failures['tampered']
    assert 'not at' in failures['gone']
