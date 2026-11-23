from __future__ import annotations

from dataclasses import replace
from typing import Any

import httpx

from app.core.config import Settings
from app.core.errors import ErrorType, ProviderError
from app.core.model_pricing import estimate_cost_usd
from app.services.llm.catalog import ModelCatalog
from app.services.llm.openai_compatible import MODEL_NOT_FOUND_MARKERS, OpenAICompatibleProvider
from app.services.llm.types import GenerationResult, normalize_approach
from app.services.ollama_client import OllamaClient
from app.services.ollama_load_guard import OllamaOverloadedError
from app.services.ollama_metrics import ollama_generation_metrics

_INFRA_HTTP_STATUSES = {429, 500, 502, 503, 504}


class ModelGateway:
    def __init__(
        self,
        *,
        ollama_client: OllamaClient,
        catalog: ModelCatalog,
        gemini: OpenAICompatibleProvider | None = None,
        openrouter: OpenAICompatibleProvider | None = None,
        vllm: OpenAICompatibleProvider | None = None,
        vllm_model: str = "",
        gemini_default_model: str = "gemini-3.6-flash",
        openrouter_default_model: str = "openai/gpt-4o-mini",
        gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai",
        openrouter_base_url: str = "https://openrouter.ai/api/v1",
        external_timeout_seconds: float = 60.0,
        openrouter_http_referer: str = "http://localhost:5173",
        openrouter_app_title: str = "TaskFlow AI",
    ) -> None:
        self._ollama = ollama_client
        self._catalog = catalog
        self._gemini = gemini
        self._openrouter = openrouter
        self._vllm = vllm
        self._vllm_model = vllm_model
        self._gemini_default_model = gemini_default_model
        self._openrouter_default_model = openrouter_default_model
        self._gemini_base_url = gemini_base_url
        self._openrouter_base_url = openrouter_base_url
        self._external_timeout_seconds = external_timeout_seconds
        self._openrouter_http_referer = openrouter_http_referer
        self._openrouter_app_title = openrouter_app_title

    async def aclose(self) -> None:
        if self._gemini is not None:
            await self._gemini.aclose()
        if self._openrouter is not None:
            await self._openrouter.aclose()
        if self._vllm is not None:
            await self._vllm.aclose()

    async def generate(
        self,
        *,
        model: str,
        prompt: str,
        approach: str | None,
        endpoint: str,
        allow_external_fallback: bool = False,
        keep_alive: str | int | None = None,
        options: dict[str, Any] | None = None,
        think: bool | None = False,
        provider_api_key: str | None = None,
    ) -> GenerationResult:
        client_key = _normalize_client_api_key(provider_api_key)
        normalized = normalize_approach(approach)
        if endpoint == "agent" and normalized == "external":
            raise ProviderError(
                ErrorType.EXTERNAL_AGENT_NOT_SUPPORTED,
                "External providers are not supported for /agent/chat in this slice.",
                status_code=400,
            )

        if normalized == "external":
            provider_name = self._catalog.resolve_provider(
                model=model,
                approach="external",
                client_key_supplied=client_key is not None,
            )
            return await self._external_generate(
                provider_name=provider_name,
                model=model,
                prompt=prompt,
                options=options,
                provider_api_key=client_key,
            )

        if normalized != "external" and self._vllm is not None and model == self._vllm_model:
            return await self._vllm_generate(model=model, prompt=prompt, options=options, think=think)

        if endpoint == "chat" or not allow_external_fallback or normalized == "local_only":
            return await self._ollama_generate(
                model=model,
                prompt=prompt,
                keep_alive=keep_alive,
                options=options,
                think=think,
            )

        try:
            return await self._ollama_generate(
                model=model,
                prompt=prompt,
                keep_alive=keep_alive,
                options=options,
                think=think,
            )
        except (OllamaOverloadedError, httpx.ConnectError, httpx.TimeoutException) as exc:
            return await self._fallback_or_raise(exc, requested_model=model, prompt=prompt, options=options)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in _INFRA_HTTP_STATUSES:
                raise
            return await self._fallback_or_raise(exc, requested_model=model, prompt=prompt, options=options)

    async def _fallback_or_raise(
        self,
        exc: BaseException,
        *,
        requested_model: str,
        prompt: str,
        options: dict[str, Any] | None,
    ) -> GenerationResult:
        fallback = self._fallback_provider()
        if fallback is None:
            raise exc
        result = await fallback.generate(
            model=self._fallback_model(),
            prompt=prompt,
            temperature=_option_float(options, "temperature"),
            top_p=_option_float(options, "top_p"),
        )
        return replace(
            result,
            model=requested_model,
            fallback_from="ollama",
            fallback_to=result.provider,
        )

    async def _vllm_generate(
        self,
        *,
        model: str,
        prompt: str,
        options: dict[str, Any] | None,
        think: bool | None,
    ) -> GenerationResult:
        provider_name = self._catalog.resolve_provider(model=model, approach="local_only")
        if provider_name != "vllm" or self._vllm is None:
            raise ProviderError(
                ErrorType.MODEL_UNAVAILABLE,
                f"Model {model} is not available on vLLM.",
                status_code=404,
            )
        return await self._vllm.generate(
            model=model,
            prompt=prompt,
            temperature=_option_float(options, "temperature"),
            top_p=_option_float(options, "top_p"),
            disable_thinking=think is not True,
            capture_token_timing=True,
        )

    async def _ollama_generate(
        self,
        *,
        model: str,
        prompt: str,
        keep_alive: str | int | None,
        options: dict[str, Any] | None,
        think: bool | None,
    ) -> GenerationResult:
        self._catalog.resolve_provider(model=model, approach="local_only")
        try:
            raw = await self._ollama.generate(
                model,
                prompt,
                keep_alive=keep_alive,
                options=options,
                think=think,
            )
        except httpx.HTTPStatusError as exc:
            body = (exc.response.text or "").lower()
            if exc.response.status_code in {400, 404} and any(
                marker in body for marker in MODEL_NOT_FOUND_MARKERS
            ):
                raise ProviderError(
                    ErrorType.MODEL_UNAVAILABLE,
                    exc.response.text or f"Model {model} is unavailable on Ollama.",
                    status_code=404,
                ) from exc
            raise
        response_text = str(raw.get("response") or "")
        prompt_tokens = _estimate_tokens(prompt)
        completion_tokens = _estimate_tokens(response_text)
        return GenerationResult(
            response=response_text,
            model=model,
            provider="ollama",
            provider_response_model_id=str(raw.get("model") or model),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_estimated=True,
            finish_reason="stop",
            estimated_cost_usd=estimate_cost_usd(
                provider="ollama",
                model=model,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
            ),
            ollama_metrics=ollama_generation_metrics(raw),
        )

    async def _external_generate(
        self,
        *,
        provider_name: str,
        model: str,
        prompt: str,
        options: dict[str, Any] | None,
        provider_api_key: str | None = None,
    ) -> GenerationResult:
        client_key = _normalize_client_api_key(provider_api_key)
        if client_key is not None:
            if provider_name == "gemini":
                provider = OpenAICompatibleProvider(
                    provider_name="gemini",
                    base_url=self._gemini_base_url,
                    api_key=client_key,
                    timeout_seconds=self._external_timeout_seconds,
                )
            else:
                provider = OpenAICompatibleProvider(
                    provider_name=provider_name,
                    base_url=self._openrouter_base_url,
                    api_key=client_key,
                    timeout_seconds=self._external_timeout_seconds,
                    extra_headers={
                        "HTTP-Referer": self._openrouter_http_referer,
                        "X-Title": self._openrouter_app_title,
                    },
                )
            try:
                return await provider.generate(
                    model=model,
                    prompt=prompt,
                    temperature=_option_float(options, "temperature"),
                    top_p=_option_float(options, "top_p"),
                )
            finally:
                await provider.aclose()

        provider = self._gemini if provider_name == "gemini" else self._openrouter
        if provider is None:
            raise ProviderError(
                ErrorType.MODEL_UNAVAILABLE,
                f"{provider_name} is not configured.",
                status_code=503,
            )
        return await provider.generate(
            model=model,
            prompt=prompt,
            temperature=_option_float(options, "temperature"),
            top_p=_option_float(options, "top_p"),
        )

    def _fallback_provider(self) -> OpenAICompatibleProvider | None:
        if self._gemini is not None:
            return self._gemini
        return self._openrouter

    def _fallback_model(self) -> str:
        if self._gemini is not None:
            return self._gemini_default_model
        return self._openrouter_default_model

    def health_snapshot(self) -> dict[str, object]:
        return {
            "gemini_key_configured": self._gemini is not None,
            "openrouter_key_configured": self._openrouter is not None,
            "models": [
                {"id": entry.id, "provider": entry.provider, "label": entry.label}
                for entry in self._catalog.list_entries()
            ],
        }


def build_model_gateway(*, settings: Settings, ollama_client: OllamaClient) -> ModelGateway:
    extra_local = tuple(
        model
        for model in (
            settings.default_model,
            settings.default_rag_model,
            settings.embedding_model,
            settings.image_vision_model,
            settings.conversation_summary_model,
            settings.text_to_sql_model,
            settings.text_to_sql_fallback_model,
            settings.agent_default_model,
        )
        if model
    )
    gemini_key = settings.gemini_api_key.strip()
    openrouter_key = settings.openrouter_api_key.strip()
    vllm_url = settings.vllm_base_url.strip()
    vllm_model = settings.vllm_model.strip()
    catalog = ModelCatalog(
        extra_local_models=extra_local,
        vllm_models=(vllm_model,) if vllm_url and vllm_model else (),
        gemini_configured=bool(gemini_key),
        openrouter_configured=bool(openrouter_key),
    )
    gemini = (
        OpenAICompatibleProvider(
            provider_name="gemini",
            base_url=settings.gemini_base_url,
            api_key=gemini_key,
            timeout_seconds=settings.external_request_timeout_seconds,
        )
        if gemini_key
        else None
    )
    openrouter = (
        OpenAICompatibleProvider(
            provider_name="openrouter",
            base_url=settings.openrouter_base_url,
            api_key=openrouter_key,
            timeout_seconds=settings.external_request_timeout_seconds,
            extra_headers={
                "HTTP-Referer": settings.openrouter_http_referer,
                "X-Title": settings.openrouter_app_title,
            },
        )
        if openrouter_key
        else None
    )
    vllm = (
        OpenAICompatibleProvider(
            provider_name="vllm",
            base_url=vllm_url,
            api_key=settings.vllm_api_key,
            timeout_seconds=settings.vllm_request_timeout_seconds,
        )
        if vllm_url and vllm_model
        else None
    )
    return ModelGateway(
        ollama_client=ollama_client,
        catalog=catalog,
        gemini=gemini,
        openrouter=openrouter,
        vllm=vllm,
        vllm_model=vllm_model if vllm is not None else "",
        gemini_default_model=settings.gemini_default_model,
        openrouter_default_model=settings.openrouter_default_model,
        gemini_base_url=settings.gemini_base_url,
        openrouter_base_url=settings.openrouter_base_url,
        external_timeout_seconds=settings.external_request_timeout_seconds,
        openrouter_http_referer=settings.openrouter_http_referer,
        openrouter_app_title=settings.openrouter_app_title,
    )


def _normalize_client_api_key(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    return stripped


def _estimate_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4)


def _option_float(options: dict[str, Any] | None, key: str) -> float | None:
    if not options:
        return None
    value = options.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)
