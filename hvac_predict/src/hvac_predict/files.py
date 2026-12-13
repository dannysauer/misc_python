"""Read and write the tool's own files safely."""

import fcntl
import json
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .errors import ConfigError


def write_atomically(path: Path, content: str) -> None:
    """Replace ``path`` with ``content`` in a single step.

    The content goes to a private temporary file first. A reader never sees
    half a file, and a file someone else planted under a predictable name is
    never written through.
    """
    try:
        handle, scratch = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.")
        try:
            with os.fdopen(handle, "w") as file:
                file.write(content)
            os.replace(scratch, path)
        except BaseException:
            Path(scratch).unlink(missing_ok=True)
            raise
    except OSError as error:
        raise ConfigError(f"cannot write {path}: {error.strerror or error}") from error


def read_json(path: Path, limit: int) -> Any:
    """Read a JSON file of at most ``limit`` characters, and raise ValueError for any other.

    The tool's own files are small. One that is not has been put there by
    something else, and is not read into memory to find that out.
    """
    with path.open() as file:
        text = file.read(limit + 1)
    if len(text) > limit:
        raise ValueError(f"{path.name} is longer than anything this tool writes")
    try:
        return json.loads(text)
    except RecursionError as error:
        raise ValueError(f"{path.name} is nested too deep to read") from error


@contextmanager
def held_by_one_run(path: Path) -> Iterator[None]:
    """Keep ``path`` to one run at a time, and fail at once if another run has it.

    A run reads the file, talks to two servers and writes it back. A second
    run in between would have its record overwritten by the first.
    """
    lock = path.with_name(f"{path.name}.lock")
    try:
        handle = lock.open("w")
    except OSError as error:
        raise ConfigError(f"cannot write {lock}: {error.strerror or error}") from error
    with handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ConfigError(
                f"another run of hvac-predict is using {path}; try again when it has finished"
            ) from error
        yield
