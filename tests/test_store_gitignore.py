"""Files-backend .gitignore materialization (issue #12).

When ``write_gitignore=True`` is passed to ``FilesBackend`` (or forwarded
through ``store.put`` / ``store.migrate``), the backend creates a fail-closed
``.gitignore`` on the first write, ignoring everything except public shards.
Reads never create the file; existing files are never overwritten.
"""

from __future__ import annotations

import shutil
import subprocess
import threading

import pytest

import data_refinery.store as store
from data_refinery.store.backends.files import FilesBackend, build
from data_refinery.store.envelope import Envelope, Scope

_GITIGNORE_CONTENT = "*\n!.gitignore\n!*__public.jsonl\n"


# ------------------------------------------------------------------
# Content / existence
# ------------------------------------------------------------------


def test_gitignore_content_after_upsert(tmp_path) -> None:
    """A write_gitignore=True upsert creates .gitignore with the canonical content."""
    backend = FilesBackend(base_dir=str(tmp_path), write_gitignore=True)
    backend.upsert(Envelope(id="a", content="hello"))
    gi = tmp_path / ".gitignore"
    assert gi.exists()
    assert gi.read_text() == _GITIGNORE_CONTENT


def test_default_no_gitignore(tmp_path) -> None:
    """Default (write_gitignore=False) never creates .gitignore."""
    backend = FilesBackend(base_dir=str(tmp_path))
    backend.upsert(Envelope(id="a", content="hello"))
    assert not (tmp_path / ".gitignore").exists()


def test_read_does_not_create_gitignore(tmp_path) -> None:
    """get()/list() with write_gitignore=True must NOT create .gitignore."""
    backend = FilesBackend(base_dir=str(tmp_path), write_gitignore=True)
    # No envelopes yet — reads on an empty store
    assert backend.get("nope", Scope("default", "public")) is None
    assert backend.list(Scope("default", "public")) == []
    assert not (tmp_path / ".gitignore").exists()


def test_existing_gitignore_never_overwritten(tmp_path) -> None:
    """A pre-existing .gitignore with different content is never clobbered."""
    gi = tmp_path / ".gitignore"
    gi.write_text("my-custom-rules\n")
    backend = FilesBackend(base_dir=str(tmp_path), write_gitignore=True)
    backend.upsert(Envelope(id="a", content="hello"))
    assert gi.read_text() == "my-custom-rules\n"


# ------------------------------------------------------------------
# Real git integration
# ------------------------------------------------------------------


@pytest.mark.skipif(
    shutil.which("git") is None,
    reason="git not installed",
)
def test_git_check_ignore_private_ignored_public_tracked(tmp_path) -> None:
    """In a real git repo, private shards are ignored and public shards are tracked."""
    # Initialise a git repo inside tmp_path
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@test.com"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )

    backend = FilesBackend(base_dir=str(tmp_path), write_gitignore=True)
    backend.upsert(Envelope(id="priv", content="secret", scope=Scope("myapp", "private")))
    backend.upsert(Envelope(id="pub", content="hello", scope=Scope("myapp", "public")))

    private_file = tmp_path / "myapp__private.jsonl"
    public_file = tmp_path / "myapp__public.jsonl"
    sidecar = tmp_path / "foo__index.bin"
    sidecar.write_text("sidecar")

    # Private shard is ignored
    result = subprocess.run(
        ["git", "check-ignore", "-q", str(private_file)],
        cwd=tmp_path,
        capture_output=True,
    )
    assert result.returncode == 0, "private shard should be ignored"

    # Arbitrary non-public sidecar is ignored
    result = subprocess.run(
        ["git", "check-ignore", "-q", str(sidecar)],
        cwd=tmp_path,
        capture_output=True,
    )
    assert result.returncode == 0, "non-public sidecar should be ignored"

    # Public shard is NOT ignored
    result = subprocess.run(
        ["git", "check-ignore", "-q", str(public_file)],
        cwd=tmp_path,
        capture_output=True,
    )
    assert result.returncode != 0, "public shard should NOT be ignored"


# ------------------------------------------------------------------
# Factory / store.put forwarding
# ------------------------------------------------------------------


def test_build_forwards_write_gitignore(tmp_path) -> None:
    """build(base_dir=..., write_gitignore=True) returns a backend that honours the flag."""
    backend = build(base_dir=str(tmp_path), write_gitignore=True)
    assert isinstance(backend, FilesBackend)
    backend.upsert(Envelope(id="a", content="hello"))
    assert (tmp_path / ".gitignore").exists()


def test_store_put_forwards_write_gitignore(tmp_path) -> None:
    """store.put(..., backend='files', write_gitignore=True) materialises .gitignore."""
    store.put(
        Envelope(id="a", content="hello"),
        backend="files",
        base_dir=str(tmp_path),
        write_gitignore=True,
    )
    assert (tmp_path / ".gitignore").exists()
    assert (tmp_path / ".gitignore").read_text() == _GITIGNORE_CONTENT


# ------------------------------------------------------------------
# Crash hygiene
# ------------------------------------------------------------------


def test_orphan_gitignore_tmp_is_reaped_by_migrate(tmp_path) -> None:
    """A stray .gitignore.tmp (a crashed write's debris) is reaped on migrate."""
    backend = FilesBackend(base_dir=str(tmp_path), write_gitignore=True)
    backend.upsert(Envelope(id="a", content="hello"))  # scope file + .gitignore
    stray = tmp_path / ".gitignore.tmp"
    stray.write_text("debris")
    backend.migrate()  # reaps orphan temps before planning
    assert not stray.exists()
    # The real .gitignore is untouched (create-when-absent on a re-materialise).
    assert (tmp_path / ".gitignore").read_text() == _GITIGNORE_CONTENT


def test_concurrent_first_writes_never_collide(tmp_path) -> None:
    """Concurrent first-writes share no temp and never clobber: O_EXCL create-only.

    Eight independent backends on one base_dir upsert distinct scopes at once,
    all racing to materialise the single shared ``.gitignore``. Exactly one wins
    the ``O_EXCL`` create; the rest see ``FileExistsError`` and return cleanly.
    The pre-fix code used a fixed ``.gitignore.tmp`` plus an ``exists()`` check,
    so racers could collide on that temp (a spurious ``CliError``) — this guards
    against a regression to that shape.
    """
    base = str(tmp_path)
    errors: list[Exception] = []
    barrier = threading.Barrier(8)

    def worker(i: int) -> None:
        try:
            barrier.wait()  # line all writers up on the create window
            FilesBackend(base_dir=base, write_gitignore=True).upsert(
                Envelope(id=f"id-{i}", content="x", scope=Scope(f"s{i}", "public"))
            )
        except Exception as exc:  # noqa: BLE001 - record, assert on the main thread
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"concurrent upserts raised: {errors}"
    assert (tmp_path / ".gitignore").read_text() == _GITIGNORE_CONTENT
    # No stray temp debris from a lost race (the old fixed-temp failure mode).
    assert not list(tmp_path.glob(".gitignore*tmp"))
