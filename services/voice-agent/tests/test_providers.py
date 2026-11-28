"""Provider selection. Nothing here contacts LiveKit or any model provider."""

import os
from typing import Any

import pytest

from voice_agent.providers import ProviderNotConfigured, build_pipeline
from voice_agent.settings import WorkerSettings


def _settings(monkeypatch: pytest.MonkeyPatch, **env: str) -> WorkerSettings:
    for k in ("VOICE_PROVIDER", "VOICE_OPENAI_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr("voice_agent.settings._load_dotenv", lambda: None)
    return WorkerSettings.from_env()


def test_default_provider_is_openai_and_needs_its_own_key(monkeypatch: pytest.MonkeyPatch) -> None:
    s = _settings(monkeypatch, OPENAI_API_KEY="sk-ambient-must-be-ignored")
    assert s.provider == "openai"
    with pytest.raises(ProviderNotConfigured) as e:
        build_pipeline(s)
    assert e.value.missing == ["VOICE_OPENAI_API_KEY"]


def test_unknown_provider_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    s = _settings(monkeypatch, VOICE_PROVIDER="mystery")
    with pytest.raises(ProviderNotConfigured) as e:
        build_pipeline(s)
    assert "VOICE_PROVIDER" in e.value.missing[0]


def test_livekit_inference_reports_missing_livekit_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    s = _settings(monkeypatch, VOICE_PROVIDER="livekit_inference")
    for k in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(ProviderNotConfigured) as e:
        build_pipeline(s)
    assert e.value.missing == ["LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"]
    assert "VOICE_OPENAI_API_KEY" not in s.missing()


def test_livekit_inference_builds_without_any_openai_key(monkeypatch: pytest.MonkeyPatch) -> None:
    s = _settings(monkeypatch, VOICE_PROVIDER="livekit_inference")
    monkeypatch.setenv("LIVEKIT_URL", "wss://example.livekit.test")
    monkeypatch.setenv("LIVEKIT_API_KEY", "test-key")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "test-secret-value-that-is-long-enough-for-hmac")
    pipe: Any = build_pipeline(s)
    assert pipe.description["provider"] == "livekit_inference"
    assert type(pipe.stt).__module__.startswith("livekit.agents.inference")
    assert "OPENAI_API_KEY" not in os.environ


def test_plugins_are_registered_at_import_not_inside_a_job_thread() -> None:
    """LiveKit refuses plugin registration off the main thread. Importing the provider module
    must already have imported (registered) both plugins, so build_pipeline never imports them in
    a job thread. This crashed the first live call."""
    import sys

    import voice_agent.providers  # noqa: F401

    assert "livekit.plugins.silero" in sys.modules
    assert "livekit.plugins.openai" in sys.modules
