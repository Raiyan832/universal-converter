from __future__ import annotations

import itertools

import pytest

from converter import client

from . import factory


@pytest.fixture(scope="session")
def engines():
    return client.call("discover", {"hardware": True})


@pytest.fixture(scope="session")
def multimedia(engines):
    if not engines["ffmpeg"] or not engines["ffprobe"]:
        pytest.skip("FFmpeg tool pair unavailable")
    return engines


@pytest.fixture(scope="session")
def media_dir(tmp_path_factory):
    return tmp_path_factory.mktemp("generated-media")


@pytest.fixture(scope="session")
def movie(multimedia, media_dir):
    return factory.video(multimedia, media_dir / "sample.mp4")


@pytest.fixture(scope="session")
def tracks(multimedia, media_dir):
    return factory.video(multimedia, media_dir / "mix.mkv", multi=True)


@pytest.fixture(scope="session")
def clean_page(media_dir):
    return factory.page(media_dir / "invoice.png")


@pytest.fixture(scope="session")
def ruled_pdf(media_dir):
    return factory.pdf(media_dir / "report.pdf")


@pytest.fixture
def run_job(tmp_path, engines):
    seq = itertools.count()

    def run(paths, key, **opts):
        return factory.convert_fixture(paths, key, engines, tmp_path / f"work{next(seq)}", opts)

    return run
