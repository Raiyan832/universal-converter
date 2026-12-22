"""Regression cases for offline speech measurement and library selection."""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from converter.engines.documents import office_environment
from scripts import readers


def distance(left, right):
    cost = list(range(len(right) + 1))
    for i, a in enumerate(left, 1):
        line = [i]
        for j, b in enumerate(right, 1):
            line.append(min(line[-1] + 1, cost[j] + 1, cost[j - 1] + int(a != b)))
        cost = line
    return cost[-1]


def test_word_counts_and_edits():
    assert readers.tokenize("Didn't you? I didn’t.  1930.") == ["didnt", "you", "i", "didnt", "1930"]
    generator = random.Random(550012)
    for _ in range(180):
        a = generator.choices(range(16), k=generator.randrange(80))
        b = generator.choices(range(16), k=generator.randrange(90))
        assert readers.errors(a, b) == distance(a, b)


def test_selection_ignores_tar_order_and_turns_are_anonymous():
    samples = {str(i): [f"{i}-1-{j:04d}" for j in range(7)] for i in (42, 999, 56)}
    ordered = readers.selected(samples)
    assert ordered == readers.selected({k: list(reversed(v)) for k, v in reversed(samples.items())})
    assert len(set(ordered)) == 9
    spans = [(key.split("-")[0], i * 2, i * 2 + 1) for i, key in enumerate(ordered)]
    words = [dict(start=i * 2, end=i * 2 + 0.9, speaker=f"Speaker {3 - i % 3}") for i in range(9)]
    assert readers.turns(spans, words)["matched_turns"] == 9
    assert readers.turns(spans, words[1:])["matched_turns"] == 8
    assert readers.turns(spans, [])["matched_turns"] == 0
    for word in words:
        word["speaker"] = "Speaker 1"
    assert readers.turns(spans, words)["matched_turns"] == 3


def test_reference_download_is_explicit(tmp_path, monkeypatch):
    monkeypatch.setattr(readers, "CACHE", tmp_path)
    monkeypatch.setattr(readers, "fetch", lambda *args: pytest.fail("Unexpected download"))
    with pytest.raises(FileNotFoundError):
        readers.corpus("test-clean")
    (tmp_path / "test-clean.tar.gz").write_bytes(b"incomplete")
    with pytest.raises(FileNotFoundError):
        readers.corpus("test-clean")


def test_runtime_path_limited_to_private_office(tmp_path, monkeypatch):
    import os

    from converter import resources

    if os.name != "nt":
        pytest.skip("Windows-specific loader check")
    monkeypatch.setattr(resources, "ROOT", tmp_path)
    original = os.environ["PATH"]
    child = tmp_path / "tools/LibreOffice/program/soffice.com"
    assert office_environment(child)["PATH"] == original
    folder = tmp_path / "runtime/Lib/site-packages/shiboken6"
    folder.mkdir(parents=True)
    (folder / "msvcp140.dll").touch()
    assert Path(office_environment(child)["PATH"].split(";")[0]) == folder
    assert office_environment(tmp_path / "other/soffice.com")["PATH"] == original
    assert os.environ["PATH"] == original
