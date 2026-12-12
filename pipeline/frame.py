"""frame.py reads the frame: `sources.yaml`'s pinned sources, labeled, with their tier and their
license key, in frame order. `docs/registry.md` documents the file."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml
from mixedbench import registry
from mixedbench.datasets import Source
from pipeline.schema import TIERS

Key = tuple[str, str]  # (source label, object name)


@dataclass(frozen=True)
class Frame:
    tiers: dict[str, str]  # label -> tier
    sources: dict[str, Source]  # label -> pinned source
    licenses: dict[str, str]  # label -> its `license:` key, verbatim, where it has one
    labels: list[str]  # frame order: tier, then the order of `sources.yaml`

    def rank(self, key: Key) -> tuple[int, str]:
        """Frame order of an object: its source's place in the frame, then its name."""
        return (self.labels.index(key[0]), key[1])


def read_frame(registry_dir: Path) -> Frame:
    file = yaml.safe_load((registry_dir / 'sources.yaml').read_text())
    tiers, sources, licenses = {}, {}, {}
    for tier, entries in file['tiers'].items():
        for label, entry in entries.items():
            tiers[label] = tier
            sources[label] = registry.source(label, entry)
            if 'license' in entry:
                licenses[label] = entry['license']
    labels = sorted(tiers, key=lambda label: TIERS.index(tiers[label]))
    return Frame(tiers, sources, licenses, labels)
