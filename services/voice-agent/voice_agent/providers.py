"""Provider boundary: one primary pipeline (STT -> LLM -> TTS) built from settings.

The rest of the worker only sees a ``Pipeline``; swapping a provider means adding another factory
here. Nothing is faked: with a key missing, ``build_pipeline`` raises ``ProviderNotConfigured`` and
the worker fails the call with that reason.
"""

from dataclasses import dataclass
from typing import Any

from livekit.agents import inference
from livekit.plugins import openai, silero

from voice_agent.settings import WorkerSettings

# LiveKit requires plugins to be imported (registered) on the main thread. This module is imported
# by the worker at start-up, so the imports live here and not inside build_pipeline, which runs
# in a job thread.


class ProviderNotConfigured(Exception):
    def __init__(self, missing: list[str]) -> None:
        super().__init__("Speech/LLM provider is not configured: " + ", ".join(missing))
        self.missing = missing


@dataclass
class Pipeline:
    stt: Any
    llm: Any
    tts: Any
    vad: Any
    description: dict[str, str]


PROVIDERS = ("openai", "livekit_inference")


def build_pipeline(settings: WorkerSettings) -> Pipeline:
    """``VOICE_PROVIDER`` selects the pipeline: ``openai`` (default, own key) or
    ``livekit_inference`` (billed through the LiveKit project; no OpenAI key)."""
    if settings.provider == "livekit_inference":
        return _build_livekit_inference(settings)
    if settings.provider != "openai":
        raise ProviderNotConfigured(["VOICE_PROVIDER (one of: " + ", ".join(PROVIDERS) + ")"])
    if not settings.openai_api_key:
        raise ProviderNotConfigured(["VOICE_OPENAI_API_KEY"])
    key = settings.openai_api_key
    return Pipeline(
        stt=openai.STT(model=settings.stt_model, api_key=key),
        llm=openai.LLM(model=settings.llm_model, api_key=key),
        tts=openai.TTS(model=settings.tts_model, voice=settings.tts_voice, api_key=key),
        vad=silero.VAD.load(),
        description={
            "provider": "openai",
            "stt": settings.stt_model,
            "llm": settings.llm_model,
            "tts": settings.tts_model,
            "vad": "silero (local)",
        },
    )


def _build_livekit_inference(settings: WorkerSettings) -> Pipeline:
    """LiveKit Inference: STT, LLM and TTS are served through the LiveKit project and use its API
    key and secret. Constructing these clients makes no network call; usage starts with a call."""
    import os

    absent = [
        n for n in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET") if not os.environ.get(n)
    ]
    if absent:
        raise ProviderNotConfigured(absent)
    tts_kwargs: dict[str, Any] = (
        {"voice": settings.inference_tts_voice} if settings.inference_tts_voice else {}
    )
    return Pipeline(
        stt=inference.STT(model=settings.inference_stt_model),
        llm=inference.LLM(model=settings.inference_llm_model),
        tts=inference.TTS(model=settings.inference_tts_model, **tts_kwargs),
        vad=silero.VAD.load(),
        description={
            "provider": "livekit_inference",
            "stt": settings.inference_stt_model,
            "llm": settings.inference_llm_model,
            "tts": settings.inference_tts_model,
            "vad": "silero (local)",
        },
    )
