"""fetch.py fetches every source a registry object loads from into a scratch cache, each file
checked against its checksum, and reports the sources that failed, so that a link that rots opens
an issue. It prints one line per failing source, its label and the error, and exits non-zero
when any failed; the weekly workflow opens an issue per line.

pipeline:
---------
the manifest's objects
-> the objects of each source                     find_failures
-> the first error of each source, by its label   _find_first_error

Run from the repo root:

    uv run python -m pipeline.fetch
"""

from __future__ import annotations

import sys
import tempfile
from collections.abc import Mapping

from mixedbench import registry
from mixedbench.datasets import Loader, Source


# =====================================================================================
# pipeline: manifest -> objects per source -> first error per source
# =====================================================================================
def find_failures(sources: Mapping[str, Source], loader: Loader) -> dict[str, str]:
    """Per failing source, by label, the error of its first object that failed to load.
    `loader` carries the manifest: its objects are what is fetched, each file checked against
    the manifest's sha256 and a url's archive against its pin."""
    labels = {source: label for label, source in sources.items()}
    objects = {}
    for source, name in loader.manifest:
        objects.setdefault(source, []).append(name)
    failures = {}
    for source, names in objects.items():
        error = _find_first_error(loader, source, names)
        if error is not None:
            failures[labels[source]] = error
    return failures


def _find_first_error(loader: Loader, source: Source, names: list[str]) -> str | None:
    """Any exception is the source's verdict, not a crash of the run: a checksum mismatch
    (ValueError), a file the host lacks (FileNotFoundError), an unreachable host."""
    for name in names:
        try:
            loader.load(source, name)
        except Exception as error:
            return f'{type(error).__name__}: {error}'
    return None


# =====================================================================================
# main
# =====================================================================================
if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as cache:
        loader = Loader(cache, manifest=registry.manifest())
        failures = find_failures(registry.sources(), loader)
    for label, error in failures.items():
        print(f'{label}\t{error}')
    sys.exit(1 if failures else 0)
