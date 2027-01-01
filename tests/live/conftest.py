import pytest

from tests.live.helpers import World, learn


@pytest.fixture(scope="session")
def learned():
    return learn()


@pytest.fixture
def world(tmp_path, learned):
    world = World(tmp_path, *learned)
    yield world
    world.journal.close()
