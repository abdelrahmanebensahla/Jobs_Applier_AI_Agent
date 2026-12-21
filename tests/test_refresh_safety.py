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
from aihawk.library import Library, LibraryError, Stopped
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


def test_a_refresh_during_the_download_at_start_waits_for_it_and_both_end_well(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # On 2026-12-21 the download at start and a refresh fetched the same delta into the same .part file at once: the second to
    # finish found it already renamed, and the refresh failed with FileNotFoundError.
    from test_jobs import chunk

    site = tmp_path / "site"
    chunk(site / "b1" / "jobs_0.parquet", [("https://a/1", "Old title", "x" * 300)])
    chunk(site / "delta-b2.parquet", [("add", "https://a/1", "New title", "x" * 300)])
    first = {"build": "b1", "base_url": (site / "b1").as_posix(), "deltas": [], "chunks": [{"name": "jobs_0.parquet", "rows": 1}]}
    library = Library(tmp_path / "here")
    library.sync(first, "unused")
    newer = {**first, "build": "b2", "deltas": [{"build": "b2", "after": "b1", "url": (site / "delta-b2.parquet").as_posix()}]}
    renamed: list[str] = []
    real = Path.replace

    def slow(self: Path, target: Path) -> Path:
        if self.suffix == ".part" and target.suffix == ".parquet":
            # A large delta: the other sync has all the time it needs to start the same one.
            time.sleep(0.3)
            renamed.append(Path(target).name)
        return real(self, target)

    monkeypatch.setattr(Path, "replace", slow)
    failures: list[BaseException] = []

    def run() -> None:
        try:
            library.sync(newer, "unused")
        except BaseException as error:  # noqa: BLE001  Kept to fail the test on this thread's behalf.
            failures.append(error)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert not failures
    assert renamed == ["delta-b2.parquet"], "the second sync found the delta here and did not fetch it again"
    assert [path.name for path in library.delta_files()] == ["delta-b2.parquet"]
    assert not list((tmp_path / "here").rglob("*.part"))


def test_a_sync_waiting_for_another_stops_when_aihawk_closes(tmp_path: Path) -> None:
    library = synced(tmp_path)
    library.stopping.set()
    with pytest.raises(Stopped):
        library.sync({"build": "unused"}, "unused")
