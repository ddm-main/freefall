"""NVIDIA NIM Chat Completions (OpenAI format), streamed.

Uses https://integrate.api.nvidia.com/v1/chat/completions with NVIDIA_API_KEY.
"""

from __future__ import annotations

from .base import ProviderError
from .openai_compatible import OpenAICompatibleProvider


class NvidiaProvider(OpenAICompatibleProvider):
    vendor = "nvidia"

    def headers(self) -> dict[str, str]:
        if not self._key:
            raise ProviderError("no NVIDIA API key (set NVIDIA_API_KEY)")
        return super().headers()


def create(model: str, config) -> NvidiaProvider:
    return NvidiaProvider(model, config.api_key("nvidia"), config.base_url("nvidia"))
