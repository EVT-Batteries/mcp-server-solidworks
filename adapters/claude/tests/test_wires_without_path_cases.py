"""Offline tests: wires_without_path on the routing_status wire shape where every wire carries
`segments` (empty when the wire runs through no route segment, `segments_error` when the read
failed)."""

import sys
from pathlib import Path

_ADAPTER_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ADAPTER_DIR))
import assembly_math as am


def test_every_wire_detached_lists_all() -> None:
    wires = [{"name": "W1", "segments": []}, {"name": "W2", "segments": []}]
    assert am.wires_without_path(wires) == ["W1", "W2"]


def test_all_wires_with_path_lists_none() -> None:
    wires = [{"name": "W1", "segments": [1, 2]}, {"name": "W2", "segments": [3]}]
    assert am.wires_without_path(wires) == []


def test_segments_error_counts_as_no_path() -> None:
    wires = [
        {"name": "W1", "segments": [], "segments_error": "read failed"},
        {"name": "W2", "segments": [4]},
    ]
    assert am.wires_without_path(wires) == ["W1"]


def test_no_wires_and_older_payload() -> None:
    assert am.wires_without_path([]) is None
    # An older execution server omitted `segments` on wires without a path.
    assert am.wires_without_path([{"name": "W1"}, {"name": "W2"}]) is None
