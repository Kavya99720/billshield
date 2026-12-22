"""Claude CLI binary resolution order (AI-01). monkeypatch only: no real binary, no
subprocess, no network (NFR-02)."""
import pytest
from pydantic import BaseModel

import app.llm as llm


class _Reply(BaseModel):
    ok: bool


def _no_legacy(monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "_legacy_claude_path", lambda: tmp_path / "missing" / "claude.exe")


def test_ai01_claude_bin_env_wins_over_path_and_legacy(monkeypatch, tmp_path):
    """CLAUDE_BIN is first, even when `claude` is on PATH and the legacy file exists. (AI-01)"""
    legacy = tmp_path / "claude.exe"
    legacy.write_text("")
    monkeypatch.setattr(llm, "_legacy_claude_path", lambda: legacy)
    monkeypatch.setattr(llm.shutil, "which", lambda name: "/usr/bin/claude")
    monkeypatch.setenv("CLAUDE_BIN", "/custom/claude")
    assert llm.resolve_claude_bin() == "/custom/claude"


def test_ai01_explicit_claude_bin_is_not_checked_for_existence(monkeypatch, tmp_path):
    """A CLAUDE_BIN pointing nowhere is returned as given, so the call fails fast later
    (the NFR-08 e2e setup relies on this). (AI-01)"""
    missing = str(tmp_path / "does-not-exist")
    monkeypatch.setenv("CLAUDE_BIN", missing)
    assert llm.resolve_claude_bin() == missing


def test_ai01_path_lookup_is_second(monkeypatch, tmp_path):
    """With CLAUDE_BIN unset, shutil.which("claude") beats the legacy path. (AI-01)"""
    legacy = tmp_path / "claude.exe"
    legacy.write_text("")
    monkeypatch.setattr(llm, "_legacy_claude_path", lambda: legacy)
    monkeypatch.delenv("CLAUDE_BIN", raising=False)
    seen = []

    def fake_which(name):
        seen.append(name)
        return "/usr/local/bin/claude"

    monkeypatch.setattr(llm.shutil, "which", fake_which)
    assert llm.resolve_claude_bin() == "/usr/local/bin/claude"
    assert seen == ["claude"]


def test_ai01_empty_claude_bin_is_treated_as_unset(monkeypatch, tmp_path):
    """An empty CLAUDE_BIN (as in .env.example) falls through to PATH. (AI-01)"""
    _no_legacy(monkeypatch, tmp_path)
    monkeypatch.setenv("CLAUDE_BIN", "")
    monkeypatch.setattr(llm.shutil, "which", lambda name: "/opt/claude")
    assert llm.resolve_claude_bin() == "/opt/claude"


def test_ai01_legacy_path_is_last_fallback(monkeypatch, tmp_path):
    """Only when CLAUDE_BIN is unset and nothing is on PATH is the legacy file used. (AI-01)"""
    legacy = tmp_path / "claude.exe"
    legacy.write_text("")
    monkeypatch.setattr(llm, "_legacy_claude_path", lambda: legacy)
    monkeypatch.delenv("CLAUDE_BIN", raising=False)
    monkeypatch.setattr(llm.shutil, "which", lambda name: None)
    assert llm.resolve_claude_bin() == str(legacy)


def test_ai01_nothing_found_raises_error_naming_claude_bin(monkeypatch, tmp_path):
    """No env var, nothing on PATH, no legacy file: a clear error that names CLAUDE_BIN. (AI-01)"""
    _no_legacy(monkeypatch, tmp_path)
    monkeypatch.delenv("CLAUDE_BIN", raising=False)
    monkeypatch.setattr(llm.shutil, "which", lambda name: None)
    with pytest.raises(llm.ClaudeBinaryNotFound) as exc:
        llm.resolve_claude_bin()
    assert "CLAUDE_BIN" in str(exc.value)


def test_ai01_provider_resolves_lazily_and_never_spawns_when_binary_missing(monkeypatch, tmp_path):
    """Constructing the provider never raises; a missing binary raises at complete() time,
    before any subprocess is started. (AI-01, AI-02)"""
    _no_legacy(monkeypatch, tmp_path)
    monkeypatch.delenv("CLAUDE_BIN", raising=False)
    monkeypatch.setattr(llm.shutil, "which", lambda name: None)

    def boom(*args, **kwargs):
        raise AssertionError("subprocess must not run when the binary is missing")

    monkeypatch.setattr(llm.subprocess, "run", boom)
    provider = llm.ClaudeCliProvider()  # must not raise
    with pytest.raises(llm.ClaudeBinaryNotFound):
        provider.complete("system", "user", 1)


def test_ai02_missing_binary_surfaces_as_ai_unavailable(monkeypatch, tmp_path):
    """Through call_llm, a missing binary is an ordinary ai_unavailable failure (so a case
    becomes analysis_partial), not an uncaught crash. (AI-01, AI-02)"""
    _no_legacy(monkeypatch, tmp_path)
    monkeypatch.delenv("CLAUDE_BIN", raising=False)
    monkeypatch.setattr(llm.shutil, "which", lambda name: None)
    monkeypatch.setattr(llm, "RETRY_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(llm.subprocess, "run", lambda *a, **k: pytest.fail("no subprocess"))
    with pytest.raises(llm.LLMError) as exc:
        llm.call_llm(
            system="s", user_parts={"bill_data": "x"}, identity=None, schema_model=_Reply,
            provider=llm.ClaudeCliProvider(),
        )
    assert exc.value.error_code == llm.AI_UNAVAILABLE
