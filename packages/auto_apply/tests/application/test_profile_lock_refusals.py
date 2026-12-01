"""Why the profile lock refused, and OneDrive found the way Windows reports it.

Both found by live runs on 2026-11-30:

* exFAT stick, re-inserted while its old mount lingered: every write failed
  with an I/O error, and AA reported "profile-locked" — which the person is
  told as "another AA window is using this profile".
* Windows PC with the checkout inside OneDrive: ``detect_sync_root`` returned
  None, because it copied ``os.environ`` into a dict, and on Windows that copy
  holds ``ONEDRIVE`` (upper case) while the code looked up ``OneDrive``.

TEETH unless labelled: each fails against fb16e82 for the reason it names.
Names are read off the modules so that, run against fb16e82, each pin fails
on what the code does rather than on an import.
"""

from __future__ import annotations

import errno
from pathlib import Path

import pytest

from auto_apply.application.services import profile_lock as pl
from auto_apply.application.services.data_processing import submit_intent_journal as sij
from auto_apply.application.workflows import applications_workflow as aw

HELD = getattr(pl, "HELD", "held")
STORAGE = getattr(pl, "STORAGE", "storage")
UNSUPPORTED = getattr(pl, "UNSUPPORTED", "unsupported")
PROFILE_STORAGE = getattr(sij, "PROFILE_STORAGE", "profile-storage-unwritable")
PROFILE_LOCK_UNSUPPORTED = getattr(sij, "PROFILE_LOCK_UNSUPPORTED", "profile-lock-unsupported")


def _journal(tmp_path: Path, lock: pl.ProfileLock) -> sij.SubmitIntentJournal:
    return sij.SubmitIntentJournal(tmp_path / "p.journal", "p", lock)


def _refusal_on_arm(tmp_path: Path, lock: pl.ProfileLock) -> str:
    with pytest.raises(sij.ArmRefused) as refused:
        _journal(tmp_path, lock).arm("acme.example|/jobs/1", "https://acme.example/jobs/1")
    return refused.value.reason


# ── why the lock refused ──────────────────────────────────────────────────


def test_a_lock_file_that_cannot_be_opened_is_a_storage_failure(tmp_path: Path) -> None:
    """TEETH: at fb16e82 an unopenable lock file (here: its folder is a file;
    live: a stick pulled and put back) was reported as "profile-locked"."""
    (tmp_path / "not-a-folder").write_text("x")
    lock = pl.ProfileLock(tmp_path / "not-a-folder" / "p.lock")
    assert not lock.acquire()
    assert getattr(lock, "refusal", None) == STORAGE
    assert _refusal_on_arm(tmp_path, lock) == PROFILE_STORAGE


@pytest.mark.skipif(not pl.lock_supported() or pl.sys.platform == "win32",
                    reason="exercises the POSIX flock path")
def test_an_io_error_while_locking_is_a_storage_failure(tmp_path: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """TEETH: the dead-mount case itself — the file opens (from cache) but
    locking it fails with EIO. At fb16e82 that read as "profile-locked"."""
    import fcntl

    def dead_disk(*_a: object) -> None:
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(fcntl, "flock", dead_disk)
    lock = pl.ProfileLock(tmp_path / "p.lock")
    assert not lock.acquire()
    assert getattr(lock, "refusal", None) == STORAGE
    assert _refusal_on_arm(tmp_path, lock) == PROFILE_STORAGE


def test_a_lock_another_process_holds_is_still_profile_locked(tmp_path: Path) -> None:
    """GUARD: real contention keeps its name and its message."""
    first = pl.ProfileLock(tmp_path / "p.lock")
    assert first.acquire()
    second = pl.ProfileLock(tmp_path / "p.lock")
    assert not second.acquire()
    assert getattr(second, "refusal", HELD) == HELD
    assert _refusal_on_arm(tmp_path, second) == sij.PROFILE_LOCKED


def test_no_os_lock_on_this_platform_is_its_own_refusal(tmp_path: Path,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    """TEETH: at fb16e82 a platform with no OS lock also read as "another AA
    window is using this profile"."""
    monkeypatch.setattr(pl, "lock_supported", lambda: False)
    lock = pl.ProfileLock(tmp_path / "p.lock")
    assert not lock.acquire()
    assert getattr(lock, "refusal", None) == UNSUPPORTED
    assert _refusal_on_arm(tmp_path, lock) == PROFILE_LOCK_UNSUPPORTED


def test_a_later_success_clears_the_refusal(tmp_path: Path) -> None:
    """GUARD: once the holder lets go, the next acquire succeeds and says so."""
    first = pl.ProfileLock(tmp_path / "p.lock")
    second = pl.ProfileLock(tmp_path / "p.lock")
    assert first.acquire() and not second.acquire()
    first.release()
    assert second.acquire()
    assert getattr(second, "refusal", None) is None


def test_each_refusal_tells_the_person_something_different() -> None:
    """TEETH: at fb16e82 the two new reasons had no words for the person."""
    texts = [aw._ARM_REFUSALS.get(r, "") for r in
             (sij.PROFILE_LOCKED, PROFILE_STORAGE, PROFILE_LOCK_UNSUPPORTED)]
    assert all(texts) and len(set(texts)) == 3
    assert "another AA window" not in texts[1] and "another AA window" not in texts[2]


# ── OneDrive, as Windows reports it ─────────────────────────────────────────


def test_onedrive_is_found_under_the_name_windows_gives_it(tmp_path: Path) -> None:
    """TEETH: on Windows ``dict(os.environ)`` holds ``ONEDRIVE``. At fb16e82
    only the mixed-case ``OneDrive`` key was looked up, so the PC whose
    checkout sits in C:\\Users\\user\\OneDrive got None."""
    root = tmp_path / "OneDrive"
    data = root / "Documents" / "GitHub" / "AA" / "dev_data" / "journals"
    found = pl.detect_sync_root(data, env={"ONEDRIVE": str(root)}, home=tmp_path / "home")
    assert found is not None and found.startswith("OneDrive")


def test_onedrive_is_found_from_its_own_record_without_any_variable(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """TEETH: OneDrive records each account's folder in the registry
    (``UserFolder``); a process started without the variables still finds
    it. At fb16e82 only the variables were read."""
    root = tmp_path / "OneDrive - Acme"
    monkeypatch.setattr(pl, "_onedrive_registry_roots", lambda: [root], raising=False)
    found = pl.detect_sync_root(root / "AA" / "journals", env={}, home=tmp_path / "home")
    assert found is not None and found.startswith("OneDrive")


def test_the_registry_is_only_read_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """GUARD: elsewhere the reader returns nothing and never imports winreg."""
    monkeypatch.setattr(pl.sys, "platform", "linux")
    assert pl._onedrive_registry_roots() == []


def test_a_path_outside_every_root_is_still_not_claimed(tmp_path: Path) -> None:
    """GUARD: matching names without regard to case does not widen what is
    inside: a sibling with a common prefix is still outside."""
    root = tmp_path / "OneDrive"
    assert pl.detect_sync_root(tmp_path / "OneDriveBackup" / "x", env={"onedrive": str(root)},
                               home=tmp_path / "home") is None
