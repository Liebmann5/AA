"""TEETH pins for pre-session GUI profile export through the profile repository."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from auto_apply.adapters.primary.gui import app as app_mod
from auto_apply.adapters.secondary.persistence.profile_repository import (
    ProfileRepository,
)
from auto_apply.domain.models.profile import UserProfile


def _valid_profile_payload() -> dict[str, Any]:
    return {
        "profile_name": "library_patron",
        "personal_info": {
            "first_name": "Jordan",
            "last_name": "Rivera",
            "email": "jordan.rivera@example.com",
            "phone_number": "312-555-0148",
            "street_address": "100 Main St",
            "city": "Chicago",
            "state": "IL",
            "zip_code": "60601",
            "country": "United States",
        },
        "links": {},
        "career_summary": (
            "Operations analyst experienced with local-first reporting workflows "
            "and structured quality audits."
        ),
        "search_preferences": {
            "desired_job_titles": ["Operations Analyst"],
            "preferred_locations": ["Chicago, IL"],
        },
        "legal_info": {
            "has_work_authorization": True,
            "requires_sponsorship": False,
        },
    }


def test_export_profile_dialog_runs_before_any_session_when_controller_is_none(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TEETH: File -> Export Profile exports via the window's profile repository
    when no session has started (controller is None), and gives a plain notice
    instead of returning silently when no profile is loaded."""
    fake_data_dir = tmp_path / "data"
    repo = ProfileRepository(storage_dir=fake_data_dir / "profiles")
    profile = UserProfile.model_validate(_valid_profile_payload())
    repo.save_profile(profile)

    monkeypatch.setattr(app_mod, "USER_DATA_DIR", fake_data_dir, raising=False)

    export_target_dir = tmp_path / "usb_transfer"
    export_target_dir.mkdir()

    askdir_calls: list[dict[str, Any]] = []
    okcancel_calls: list[tuple[str, str]] = []
    info_calls: list[tuple[str, str]] = []
    error_calls: list[tuple[str, str]] = []

    def _fake_askdirectory(**kwargs: Any) -> str:
        askdir_calls.append(kwargs)
        return str(export_target_dir)

    def _decline_okcancel(title: str, message: str, **_kwargs: Any) -> bool:
        okcancel_calls.append((title, message))
        return False

    def _accept_okcancel(title: str, message: str, **_kwargs: Any) -> bool:
        okcancel_calls.append((title, message))
        return True

    def _fake_showinfo(title: str, message: str, **_kwargs: Any) -> None:
        info_calls.append((title, message))

    def _fake_showerror(title: str, message: str, **_kwargs: Any) -> None:
        error_calls.append((title, message))

    monkeypatch.setattr(app_mod.filedialog, "askdirectory", _fake_askdirectory)
    monkeypatch.setattr(app_mod.messagebox, "askokcancel", _decline_okcancel)
    monkeypatch.setattr(app_mod.messagebox, "showinfo", _fake_showinfo)
    monkeypatch.setattr(app_mod.messagebox, "showerror", _fake_showerror)

    window = app_mod.AutoApplyApp.__new__(app_mod.AutoApplyApp)
    window._repo = repo
    window.controller = None
    window.profile = None

    # 1. No profile loaded: plain message shown, never silent, no folder prompt.
    window._export_profile_dialog()
    assert len(info_calls) == 1
    assert "profile" in info_calls[0][0].lower() or "profile" in info_calls[0][1].lower()
    assert askdir_calls == []
    assert error_calls == []

    # 2. Profile loaded, controller still None: declining warning writes nothing.
    info_calls.clear()
    window.profile = profile
    window._export_profile_dialog()
    assert len(askdir_calls) == 1
    assert Path(askdir_calls[0]["initialdir"]) == fake_data_dir / "exports"
    assert len(okcancel_calls) == 1
    assert "unencrypted plaintext" in okcancel_calls[0][1].lower()
    assert list(export_target_dir.glob("*.json")) == []
    assert info_calls == []

    # 3. Profile loaded, controller still None: confirming writes exported JSON.
    monkeypatch.setattr(app_mod.messagebox, "askokcancel", _accept_okcancel)
    window._export_profile_dialog()
    written_path = export_target_dir / "library_patron.json"
    assert written_path.is_file()
    assert len(info_calls) == 1
    assert info_calls[0][0] == "Profile exported"
    assert str(written_path) in info_calls[0][1]
    assert error_calls == []


def test_export_profile_dialog_surfaces_repository_error_when_controller_is_none(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TEETH: Repository export errors are surfaced via messagebox.showerror even
    when no session controller exists."""
    fake_data_dir = tmp_path / "data"
    repo = ProfileRepository(storage_dir=fake_data_dir / "profiles")
    profile = UserProfile.model_validate(_valid_profile_payload())
    repo.save_profile(profile)

    export_target_dir = tmp_path / "usb_transfer"
    export_target_dir.mkdir()
    # Pre-populate the destination file so ProfileRepository.export_profile
    # raises FileExistsError (overwrite defaults to False).
    (export_target_dir / "library_patron.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(app_mod, "USER_DATA_DIR", fake_data_dir, raising=False)
    monkeypatch.setattr(
        app_mod.filedialog,
        "askdirectory",
        lambda **_kwargs: str(export_target_dir),
    )
    monkeypatch.setattr(
        app_mod.messagebox,
        "askokcancel",
        lambda *_args, **_kwargs: True,
    )

    error_calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        app_mod.messagebox,
        "showerror",
        lambda title, message, **_kwargs: error_calls.append((title, message)),
    )

    window = app_mod.AutoApplyApp.__new__(app_mod.AutoApplyApp)
    window._repo = repo
    window.controller = None
    window.profile = profile

    window._export_profile_dialog()
    assert len(error_calls) == 1
    assert error_calls[0][0] == "Export failed"
    assert "library_patron.json" in error_calls[0][1]
