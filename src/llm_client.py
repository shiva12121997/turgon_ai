from dataclasses import dataclass
import json
import logging
import re
from typing import Any, Callable

import httpx

from src.config import LLMConfig

logger = logging.getLogger(__name__)

# Approximate blended cost per 1M tokens for observability estimates
MODEL_COST_PER_1M_TOKENS = {
    "gemini-2.0-flash": 0.15,
    "gpt-4o-mini": 0.30,
    "claude-3-5-haiku-latest": 0.80,
    "ollama": 0.0,
    "fallback": 0.0,
}


@dataclass
class LLMResponse:
    content: str
    parsed_json: dict[str, Any] | list[Any] | None
    tokens_used: int
    estimated_cost_usd: float
    provider: str
    model: str
    used_fallback: bool = False


class LLMClient:
    """Minimal, provider-agnostic LLM client with deterministic offline fallback."""

    def __init__(self, cfg: LLMConfig | None = None):
        self.cfg = cfg or LLMConfig()
        self.total_tokens = 0
        self.total_cost_usd = 0.0

    def _is_live_configured(self) -> bool:
        if self.cfg.provider == "fallback":
            return False
        if self.cfg.provider == "ollama":
            return True
        return bool(self.cfg.api_key)

    def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        fallback_fn: Callable[[], dict[str, Any] | list[Any]],
        temperature: float = 0.0,
    ) -> LLMResponse:
        if not self._is_live_configured():
            data = fallback_fn()
            return LLMResponse(
                content=json.dumps(data, indent=2),
                parsed_json=data,
                tokens_used=0,
                estimated_cost_usd=0.0,
                provider="fallback",
                model="deterministic-local",
                used_fallback=True,
            )

        try:
            text, tokens = self._call_provider(system_prompt, user_prompt, temperature)
            parsed = self._extract_json(text)
            rate = MODEL_COST_PER_1M_TOKENS.get(self.cfg.model, 0.25)
            cost = round((tokens / 1_000_000) * rate, 6)
            self.total_tokens += tokens
            self.total_cost_usd += cost
            return LLMResponse(
                content=text,
                parsed_json=parsed,
                tokens_used=tokens,
                estimated_cost_usd=cost,
                provider=self.cfg.provider,
                model=self.cfg.model,
                used_fallback=False,
            )
        except Exception as exc:
            logger.warning(
                "LLM call failed (%s/%s): %s. Using deterministic fallback.",
                self.cfg.provider,
                self.cfg.model,
                exc,
            )
            data = fallback_fn()
            return LLMResponse(
                content=json.dumps(data, indent=2),
                parsed_json=data,
                tokens_used=0,
                estimated_cost_usd=0.0,
                provider="fallback",
                model="deterministic-local",
                used_fallback=True,
            )

    def _call_provider(self, system_prompt: str, user_prompt: str, temperature: float) -> tuple[str, int]:
        provider = self.cfg.provider
        if provider == "gemini":
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{self.cfg.model}:generateContent?key={self.cfg.api_key}"
            )
            payload = {
                "system_instruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"parts": [{"text": user_prompt}]}],
                "generationConfig": {
                    "temperature": temperature,
                    "responseMimeType": "application/json",
                },
            }
            resp = httpx.post(url, json=payload, timeout=45.0)
            resp.raise_for_status()
            data = resp.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            tokens = data.get("usageMetadata", {}).get("totalTokenCount", 0)
            return text, tokens

        if provider == "openai":
            resp = httpx.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {self.cfg.api_key}"},
                json={
                    "model": self.cfg.model,
                    "temperature": temperature,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                },
                timeout=45.0,
            )
            resp.raise_for_status()
            data = resp.json()
            text = data["choices"][0]["message"]["content"]
            tokens = data.get("usage", {}).get("total_tokens", 0)
            return text, tokens

        if provider == "anthropic":
            resp = httpx.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": self.cfg.api_key,
                    "anthropic-version": "2023-06-01",
                },
                json={
                    "model": self.cfg.model,
                    "max_tokens": 2048,
                    "temperature": temperature,
                    "system": system_prompt,
                    "messages": [{"role": "user", "content": user_prompt}],
                },
                timeout=45.0,
            )
            resp.raise_for_status()
            data = resp.json()
            text = data["content"][0]["text"]
            usage = data.get("usage", {})
            tokens = usage.get("input_tokens", 0) + usage.get("output_tokens", 0)
            return text, tokens

        if provider == "ollama":
            resp = httpx.post(
                f"{self.cfg.ollama_base_url.rstrip('/')}/api/chat",
                json={
                    "model": self.cfg.model,
                    "stream": False,
                    "format": "json",
                    "options": {"temperature": temperature},
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                },
                timeout=60.0,
            )
            resp.raise_for_status()
            data = resp.json()
            text = data["message"]["content"]
            tokens = data.get("prompt_eval_count", 0) + data.get("eval_count", 0)
            return text, tokens

        raise ValueError(f"Unsupported LLM_PROVIDER: {provider}")

    @staticmethod
    def _extract_json(text: str) -> dict[str, Any] | list[Any]:
        cleaned = text.strip()
        fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned)
        if fence:
            cleaned = fence.group(1).strip()
        return json.loads(cleaned)
