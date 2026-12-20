"""FreeCAD 1.1 segfaults at startup for a uid with no /etc/passwd entry
(found running the Docker image as `--user 1001`). engine._nss_wrapper_env
preloads nss_wrapper for exactly that case."""

from __future__ import annotations

import os
import sys
import types
from pathlib import Path

import pytest

from dana.plugins.freecad import engine


@pytest.fixture
def unknown_uid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    lib = tmp_path / "libnss_wrapper.so"
    lib.write_bytes(b"")
    # Run the POSIX logic on any host: only this module's view of sys changes.
    monkeypatch.setattr(engine, "sys", types.SimpleNamespace(platform="linux"))
    monkeypatch.setattr(engine, "_NSS_WRAPPER_LIBS", (str(tmp_path / "missing.so"), str(lib)))
    monkeypatch.setattr(engine, "_uid_has_passwd_entry", lambda: False)
    monkeypatch.setattr(os, "getuid", lambda: 1001, raising=False)
    monkeypatch.setattr(os, "getgid", lambda: 1001, raising=False)
    monkeypatch.delenv("LD_PRELOAD", raising=False)
    return lib


def test_known_uid_needs_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(engine, "_uid_has_passwd_entry", lambda: True)
    assert engine._nss_wrapper_env(str(tmp_path)) == {}


def test_unknown_uid_without_nss_wrapper_is_left_alone(unknown_uid: Path, monkeypatch: pytest.MonkeyPatch,
                                                       tmp_path: Path) -> None:
    monkeypatch.setattr(engine, "_NSS_WRAPPER_LIBS", (str(tmp_path / "missing.so"),))
    assert engine._nss_wrapper_env(str(tmp_path)) == {}


def test_unknown_uid_gets_a_passwd_entry_via_nss_wrapper(unknown_uid: Path, tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    env = engine._nss_wrapper_env(str(home))
    assert env["LD_PRELOAD"] == str(unknown_uid)
    passwd = Path(env["NSS_WRAPPER_PASSWD"]).read_text(encoding="utf-8")
    group = Path(env["NSS_WRAPPER_GROUP"]).read_text(encoding="utf-8")
    assert f"tolercad:x:1001:1001:TolerCAD:{home}:/usr/sbin/nologin\n" in passwd
    assert "tolercad:x:1001:\n" in group
    assert Path(env["NSS_WRAPPER_PASSWD"]).parent == home


def test_existing_ld_preload_is_kept(unknown_uid: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("LD_PRELOAD", "/usr/lib/libjemalloc.so")
    env = engine._nss_wrapper_env(str(tmp_path))
    assert env["LD_PRELOAD"] == f"/usr/lib/libjemalloc.so {unknown_uid}"


def test_windows_never_preloads(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(engine, "sys", types.SimpleNamespace(platform="win32"))
    monkeypatch.setattr(engine, "_uid_has_passwd_entry", lambda: False)
    assert engine._nss_wrapper_env(str(tmp_path)) == {}


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX passwd database")
def test_current_uid_lookup_matches_pwd() -> None:
    import pwd

    try:
        pwd.getpwuid(os.getuid())
        expected = True
    except KeyError:
        expected = False
    assert engine._uid_has_passwd_entry() is expected


def test_files_are_written_once(unknown_uid: Path, tmp_path: Path) -> None:
    first = engine._nss_wrapper_env(str(tmp_path))
    Path(first["NSS_WRAPPER_PASSWD"]).write_text("sentinel\n", encoding="utf-8")
    engine._nss_wrapper_env(str(tmp_path))
    assert Path(first["NSS_WRAPPER_PASSWD"]).read_text(encoding="utf-8") == "sentinel\n"
