"""The job database on this computer: the chunks of one build, downloaded one after the other, the newest postings first,
and the deltas of the builds after it: of a build, only the chunks a search over the person's days reads, all of them before
it runs. Nothing is read over the network once a chunk is here.

A posting is its newest version: the one in the latest delta that names its address, else the one in the chunks; a
delta's `drop` takes it away. The chunks can come before or after the deltas that change them, and the answer is the same,
so the deltas are fetched first, being small, and the chunks after, one by one.
"""

from __future__ import annotations

import errno
import json
import shutil
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

import duckdb

# What each posting row holds, in the chunks and in the deltas, after a delta's `op`.
COLUMNS = ("url", "title", "company", "location", "country", "posted_at", "description")
STATE = "state.json"
# Deltas kept apart before they are merged into one: a search reads them all, and a computer used every day gets five.
DELTAS_APART = 8
# A download is read this many bytes at a time, and the person is told how far it is no more often than every half second.
READ_BYTES = 1 << 18
TELL_EVERY = 0.5


class LibraryError(Exception):
    """The database cannot be brought to this computer. `status` is the server's answer when it gave one, such as 404."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class Stopped(LibraryError):
    """The download was stopped because AIHawk is closing."""


# Where duckdb puts what does not fit in memory: beside the files it reads. Left alone it writes a .tmp in the folder AIHawk was
# started from, which was in the person's OneDrive and took 7 GB there.
SPILL = "tmp"


def _literal(paths: list[Path]) -> str:
    """A list of files as SQL: a view holds no parameters."""
    return "[" + ", ".join("'" + path.as_posix().replace("'", "''") + "'" for path in paths) + "]"


def _rows(files: list[Path]) -> str:
    """The rows of these files as SQL, each with the `filename` it came from."""
    return f"read_parquet({_literal(files)}, filename = true, union_by_name = true)"


class Library:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.chunks = folder / "chunks"
        self.deltas = folder / "deltas"
        self.state: dict[str, Any] = {}
        # The days a search looks back: only the chunks holding postings that new are downloaded, all of them before a
        # search runs. None: every chunk. The owner's decision of 2026-11-09, with 15 days by default.
        self.days: int | None = None
        # Set when AIHawk closes: a download in its thread stops at its next part, instead of going on for minutes after the
        # screen is gone.
        self.stopping = threading.Event()
        # Held while a search reads the files here, and while the files change under it (a delta merged, a new build started,
        # a downloaded file put in place). On Windows a file a search has open cannot be deleted or replaced: without this, a
        # refresh that merged the deltas while the scoring read a description failed with "file in use".
        self.lock = threading.RLock()
        # Held by a sync from start to end: one at a time. The download of the jobs at start and a refresh (F5) run in two
        # threads; both fetched the same delta into the same .part file, and the one that finished second found its .part
        # already renamed by the other: "Cannot save the jobs on this computer (FileNotFoundError ...)" on 2026-12-21. The
        # second now waits, then finds the deltas here and downloads only what is still missing.
        self.syncing = threading.RLock()
        if (folder / STATE).is_file():
            try:
                self.state = json.loads((folder / STATE).read_text(encoding="utf-8"))
            except ValueError:
                self.state = {}

    # What is here.

    def chunk_files(self) -> list[Path]:
        """The chunks downloaded so far, in the order they came."""
        have = set(self.state.get("have", []))
        return [self.chunks / chunk["name"] for chunk in self.state.get("chunks", []) if chunk["name"] in have and (self.chunks / chunk["name"]).is_file()]

    def delta_files(self) -> list[Path]:
        """The deltas downloaded, the oldest first: their names follow their builds' times."""
        return sorted(self.deltas.glob("delta-*.parquet")) if self.deltas.is_dir() else []

    def needed(self) -> list[dict[str, Any]]:
        """The chunks a search over `days` reads: those holding a posting that new. The chunks go newest first, so these
        are the first ones of each kind."""
        return self._recent(self.state.get("chunks", []))

    def _recent(self, chunks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if self.days is None:
            return chunks
        since = (datetime.now(UTC) - timedelta(days=self.days)).replace(tzinfo=None).isoformat()
        return [chunk for chunk in chunks if not chunk.get("newest") or chunk["newest"] >= since]

    def complete(self) -> bool:
        """Whether every chunk a search over `days` reads is here."""
        have = set(self.state.get("have", []))
        return bool(self.state.get("chunks")) and all(chunk["name"] in have for chunk in self.needed())

    def readiness(self) -> float:
        """How much of what a search over `days` reads is here, from 0 to 1: a search runs at 1."""
        if not self.state.get("chunks"):
            return 0.0
        have = set(self.state.get("have", []))
        needed = self.needed()
        total = sum(int(chunk.get("rows", 0)) or 1 for chunk in needed)
        return sum(int(chunk.get("rows", 0)) or 1 for chunk in needed if chunk["name"] in have) / total if total else 1.0

    def has_postings(self) -> bool:
        """Whether anything is here to search: the first chunk or the first delta is enough for a search to run, and each one
        that comes after makes it find more."""
        return bool(self.chunk_files() or self.delta_files())

    def bytes_of_needed(self) -> tuple[int, int]:
        """The bytes of the chunks a search over `days` reads that are here, and of all of them. 0 for both when the manifest
        gives no sizes."""
        have = set(self.state.get("have", []))
        needed = self.needed()
        return sum(int(chunk.get("bytes", 0)) for chunk in needed if chunk["name"] in have), sum(int(chunk.get("bytes", 0)) for chunk in needed)

    def connect(self) -> duckdb.DuckDBPyConnection:
        """A connection to read the files here with, which spills into this folder what does not fit in memory."""
        connection = duckdb.connect(config={"temp_directory": (self.folder / SPILL).as_posix(), "preserve_insertion_order": False})
        # Joins are written here with the small side, `newest`, on the right, the one held in memory. Left to choose, duckdb held
        # the postings and their texts instead: 23 GB of disk for two weeks of deltas.
        connection.execute("SET disabled_optimizers = 'build_side_probe_side'")
        return connection

    @staticmethod
    def _newest(connection: duckdb.DuckDBPyConnection, deltas: list[Path]) -> None:
        """`newest`, in this connection: the file that has each address's newest action, their names following their builds' times."""
        connection.execute(f"CREATE OR REPLACE TEMP TABLE newest AS SELECT url, max(filename) AS filename FROM {_rows(deltas)} GROUP BY url")

    def view(self, connection: duckdb.DuckDBPyConnection) -> bool:
        """`postings`, in this connection: every posting here at its newest, without its text but with `described` saying whether
        it has one. False when nothing has come yet."""
        chunks, deltas = self.chunk_files(), self.delta_files()
        if not chunks and not deltas:
            return False
        # Only which file has each address's newest action is kept in memory, and the rows are read from the files as a search asks
        # for them: sorting two weeks of deltas, their texts included, took 10 GB of disk.
        columns = ", ".join(column for column in COLUMNS if column != "description")
        parts = []
        if deltas:
            self._newest(connection, deltas)
        if chunks:
            # A chunk of postings with no text says so by its name: the description column is not read to know it.
            kept = " WHERE url NOT IN (SELECT url FROM newest)" if deltas else ""
            parts.append(f"SELECT {columns}, NOT contains(filename, 'titles_') AS described FROM read_parquet({_literal(chunks)}, filename = true){kept}")
        if deltas:
            rows = f"(SELECT {columns}, op, filename, description IS NOT NULL AS described FROM {_rows(deltas)})"
            parts.append(f"SELECT {columns}, described FROM {rows} AS rows SEMI JOIN newest USING (url, filename) WHERE op = 'add'")
        connection.execute("CREATE OR REPLACE TEMP VIEW postings AS " + " UNION ALL ".join(parts))
        return True

    def descriptions(self, urls: list[str]) -> list[str]:
        """The descriptions of these postings, in order; empty where there is none, or the posting is not here."""
        if not urls:
            return []
        marks = ", ".join("?" for _ in urls)
        found: dict[str, str | None] = {}
        with self.lock:
            connection = self.connect()
            try:
                if deltas := self.delta_files():
                    # Where each address's newest action is first, then the texts from those files alone.
                    newest = connection.execute(f"SELECT url, max(filename) FROM {_rows(deltas)} WHERE url IN ({marks}) GROUP BY url", urls).fetchall()
                    for file in {file for _, file in newest}:
                        here = [url for url, last in newest if last == file]
                        rows = connection.execute(
                            f"SELECT url, op, description FROM {_rows([Path(file)])} WHERE url IN ({', '.join('?' for _ in here)})", here,
                        ).fetchall()
                        found |= {url: text if op == "add" else None for url, op, text in rows}
                if (chunks := self.chunk_files()) and (left := [url for url in dict.fromkeys(urls) if url not in found]):
                    marks = ", ".join("?" for _ in left)
                    found |= dict(connection.execute(f"SELECT url, description FROM {_rows(chunks)} WHERE url IN ({marks})", left).fetchall())
            finally:
                connection.close()
        return [found.get(url) or "" for url in urls]

    # Bringing it here.

    def sync(
        self, manifest: dict[str, Any], location: str, progress: Callable[[int, int], None] = lambda done, size: None, arrived: Callable[[], None] = lambda: None,
        on_bytes: Callable[[int, int], None] = lambda done, total: None,
    ) -> None:
        """This computer's database brought to the manifest's build: the deltas it has not seen, then the chunks it does not
        have, one at a time, `arrived` told after each that changes what a search finds, `progress` the chunks here of how
        many, and `on_bytes` the bytes here of the bytes the chunks come to, at least every half second while one downloads.
        A delta chain that cannot be followed, or a build the dataset no longer has, starts over from the newest. One sync
        runs at a time: a second one waits for the first, then brings only what it left."""
        with self.syncing:
            if self.stopping.is_set():
                raise Stopped("The download was stopped.")
            self._sync(manifest, location, progress, arrived, on_bytes)

    def _sync(
        self, manifest: dict[str, Any], location: str, progress: Callable[[int, int], None], arrived: Callable[[], None],
        on_bytes: Callable[[int, int], None],
    ) -> None:
        # What a run that was ended in the middle of a search left behind.
        with self.lock:
            shutil.rmtree(self.folder / SPILL, ignore_errors=True)
        base = manifest.get("base_url") or location.replace("\\", "/").rsplit("/", 1)[0]
        if not self.state or self._chain(manifest) is None or self._longer_than_fresh(manifest):
            with self.lock:
                self._start(manifest, base)
        chain = self._chain(manifest) or []
        for delta in chain:
            if self.stopping.is_set():
                raise Stopped("The download was stopped.")
            self._fetch(delta["url"], self.deltas / delta["url"].rsplit("/", 1)[-1], lock=self.lock)
            self.state["at"] = delta["build"]
            self._save()
        self.state["at"] = manifest["build"]
        self._save()
        with self.lock:
            self._merge_deltas()
        if chain:
            # Told once, with all of them here: a search after each held the files for minutes, and the next delta waited for
            # it. A day's 1 GB took 98 minutes to come that way (2026-12-22).
            arrived()
        needed = self.needed()
        total = len(needed)
        progress(sum(1 for chunk in needed if chunk["name"] in self.state["have"]), total)
        here, size = self.bytes_of_needed()
        on_bytes(here, size)
        for chunk in needed:
            if chunk["name"] in self.state["have"]:
                continue
            told = 0.0
            partial = 0

            def read(count: int, here: int = here, size: int = size) -> None:
                nonlocal partial, told
                if self.stopping.is_set():
                    raise Stopped("The download was stopped.")
                partial += count
                if time.monotonic() - told >= TELL_EVERY:
                    told = time.monotonic()
                    on_bytes(here + partial, size)

            try:
                self._fetch(f"{self.state['base_url']}/{chunk['name']}", self.chunks / chunk["name"], read, self.lock)
            except LibraryError as error:
                gone = error.status in (401, 404)
                if not gone or self.state["build"] == manifest["build"]:
                    raise
                # The build this computer started from is gone from the dataset: the newest one, from the start.
                with self.lock:
                    self._start(manifest, base)
                self._sync(manifest, location, progress, arrived, on_bytes)
                return
            self.state["have"].append(chunk["name"])
            self._save()
            here, size = self.bytes_of_needed()
            on_bytes(here, size)
            progress(sum(1 for each in needed if each["name"] in self.state["have"]), total)
            arrived()

    def _chain(self, manifest: dict[str, Any]) -> list[dict[str, Any]] | None:
        """The deltas from the build this computer is at to the manifest's, in order; None when they cannot be followed."""
        at = self.state.get("at")
        if at == manifest["build"]:
            return []
        deltas = manifest.get("deltas", [])
        start = next((index for index, delta in enumerate(deltas) if delta["after"] == at), None)
        if start is None:
            return None
        chain = deltas[start:]
        if chain[-1]["build"] != manifest["build"] or any(later["after"] != earlier["build"] for earlier, later in pairwise(chain)):
            return None
        return chain

    def _longer_than_fresh(self, manifest: dict[str, Any]) -> bool:
        """Whether the deltas, those here and those to come, are more bytes than the newest build's chunks a search reads. After
        four days away those to come were, 1.70 GB against 1.67 (2026-12-21), and the newest postings come last by the deltas and
        first by the chunks. Those here count too: every search reads them all, and a computer used every day kept two weeks of
        them, 5.4 GB, beside a build none of whose chunks a search still read (2026-12-22). False when a size is missing."""
        chain, fresh = self._chain(manifest) or [], self._recent(manifest["chunks"])
        if not fresh or not all(part.get("bytes") for part in [*chain, *fresh]):
            return False
        kept = sum(path.stat().st_size for path in self.delta_files())
        if not chain and not kept:
            return False
        # What is still missing of the build here has to come as well.
        here, size = self.bytes_of_needed()
        return kept + sum(int(delta["bytes"]) for delta in chain) + size - here > sum(int(chunk["bytes"]) for chunk in fresh)

    def _merge_deltas(self) -> None:
        """Past DELTAS_APART, the deltas become one, each address at its newest action, under the newest one's name: what a
        search reads is the same, and it reads one file."""
        deltas = self.delta_files()
        if len(deltas) <= DELTAS_APART:
            return
        merged = deltas[-1].with_suffix(".merging")
        connection = self.connect()
        try:
            # Which file has each address's newest action, then the rows of those: the texts go from file to file, never sorted.
            self._newest(connection, deltas)
            target = merged.as_posix().replace("'", "''")
            connection.execute(f"""
                COPY (SELECT rows.* EXCLUDE (filename) FROM {_rows(deltas)} AS rows SEMI JOIN newest USING (url, filename))
                TO '{target}' (FORMAT parquet, COMPRESSION zstd)
            """)
        finally:
            connection.close()
        for delta in deltas:
            delta.unlink()
        merged.replace(deltas[-1])

    def _start(self, manifest: dict[str, Any], base: str) -> None:
        """Everything here forgotten, and the manifest's build the one to download."""
        shutil.rmtree(self.chunks, ignore_errors=True)
        shutil.rmtree(self.deltas, ignore_errors=True)
        self.state = {"build": manifest["build"], "at": manifest["build"], "base_url": base, "chunks": manifest["chunks"], "have": []}
        self._save()

    def _save(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        partial = self.folder / (STATE + ".part")
        partial.write_text(json.dumps(self.state), encoding="utf-8")
        partial.replace(self.folder / STATE)

    @staticmethod
    def _fetch(source: str, path: Path, read: Callable[[int], None] = lambda count: None, lock: threading.RLock | None = None) -> None:
        """A file into `path`, in one rename at the end: a search never reads half of one. `read` is told how many bytes
        each part of it was."""
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(".part")
        try:
            if source.startswith(("http://", "https://")):
                opened = urllib.request.urlopen(urllib.request.Request(source, headers={"User-Agent": "AIHawk"}), timeout=120)
            else:
                opened = open(source, "rb")  # noqa: SIM115  Closed by the with below.
            with opened as response, partial.open("wb") as out:
                while part := response.read(READ_BYTES):
                    out.write(part)
                    read(len(part))
        except Stopped:
            partial.unlink(missing_ok=True)
            raise
        except OSError as error:
            partial.unlink(missing_ok=True)
            if error.errno == errno.ENOSPC:
                raise LibraryError("The disk is full. AIHawk needs about 2 GB free for the jobs. Free some space, then start AIHawk again.") from error
            if not isinstance(error, (urllib.error.URLError, ConnectionError, TimeoutError)) and error.filename:
                # A file here that could not be written, which no connection mends: said as what it is.
                raise LibraryError(f"Cannot save the jobs on this computer ({type(error).__name__}: {error}). Close other AIHawk windows, then try again.") from error
            status = error.code if isinstance(error, urllib.error.HTTPError) else 0
            raise LibraryError("Cannot download the jobs. Check your internet connection, then start AIHawk again.", status) from error
        try:
            if lock is None:
                partial.replace(path)
            else:
                with lock:
                    partial.replace(path)
        except OSError as error:
            partial.unlink(missing_ok=True)
            raise LibraryError(f"Cannot save the jobs on this computer ({type(error).__name__}: {error}). Close other AIHawk windows, then try again.") from error
