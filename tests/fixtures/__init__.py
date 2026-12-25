"""XML fixtures: one MyClimate document per file."""

from pathlib import Path

_FIXTURE_DIR = Path(__file__).parent


def load_fixture(name: str) -> bytes:
    """Return the raw bytes of the named fixture file."""
    return (_FIXTURE_DIR / name).read_bytes()
