"""A refresh changes the job files while the rest of AIHawk may be reading them: each waits for the other, and a file that
cannot be saved says so as what it is, not as a lost connection."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import duckdb
import pytest

from aihawk.config import Filters
from aihawk.database import load_manifest, search
from aihawk.library import Library, LibraryError
from fakes import publish


def synced(tmp_path: Path) -> Library:
    connection = duckdb.connect()
    connection.execute("CREATE TABLE t (key VARCHAR, url VARCHAR, title VARCHAR, company VARCHAR, location VARCHAR, description VARCHAR, posted_at VARCHAR)")
    connection.execute("INSERT INTO t VALUES ('k1', 'https://jobs.lever.co/a/1', 'Python Engineer', 'Acme', 'Rome', 'Build', NULL)")
    location = publish(connection, tmp_path, 1)
    library = Library(tmp_path / "library")
    library.sync(load_manifest(location), location)
    return library


def test_a_search_waits_while_the_files_are_being_changed(tmp_path: Path) -> None:
    library = synced(tmp_path)
    done = threading.Event()

    def look() -> None:
        search(library, Filters(include=("python",)), 0)
        done.set()

    with library.lock:
        reader = threading.Thread(target=look)
        reader.start()
        time.sleep(0.3)
        # Held by the change: the search has not read the files yet.
        assert not done.is_set()
    reader.join(5)
    assert done.is_set()


def test_a_downloaded_file_that_cannot_be_put_in_place_says_it_is_this_computer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "source.parquet"
    source.write_bytes(b"data")

    def refuse(self: Path, target: Path) -> Path:
        raise PermissionError(32, "The process cannot access the file because it is being used by another process", str(target))

    monkeypatch.setattr(Path, "replace", refuse)
    with pytest.raises(LibraryError, match="Cannot save the jobs on this computer"):
        Library._fetch(str(source), tmp_path / "here" / "chunk.parquet")
    assert not (tmp_path / "here" / "chunk.part").exists()


def test_a_lost_connection_is_still_said_as_one(tmp_path: Path) -> None:
    with pytest.raises(LibraryError, match="internet connection"):
        Library._fetch("http://127.0.0.1:9/none.parquet", tmp_path / "chunk.parquet")
