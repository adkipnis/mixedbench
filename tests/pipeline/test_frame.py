"""The frame's order, read from `sources.yaml`."""

import yaml
from pipeline.frame import read_frame


def test_within_a_tier_the_frame_order_of_sources_yaml_decides_which_duplicate_survives(tmp_path):
    """nlme is listed before MEMSS and mlmRev, so a re-export folds into the nlme row; an
    alphabetical tie-break would keep MEMSS and discard the spot-checked row."""
    entries = {label: {'kind': 'cran', 'pin': '1.0'} for label in ['nlme', 'MEMSS', 'agridat']}
    sources = {'tiers': {'R': entries, 'D': {'deposit': {'kind': 'cran', 'pin': '1.0'}}}}
    (tmp_path / 'sources.yaml').write_text(yaml.safe_dump(sources, sort_keys=False))
    frame = read_frame(tmp_path)
    keys = [('deposit', 'x'), ('agridat', 'x'), ('MEMSS', 'x'), ('nlme', 'x')]
    assert sorted(keys, key=frame.rank) == [
        ('nlme', 'x'),
        ('MEMSS', 'x'),
        ('agridat', 'x'),
        ('deposit', 'x'),
    ]
