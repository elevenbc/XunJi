"""同步文本接口与带用量统计的异步 LLM 接口。"""

import inspect
import os
from dataclasses import dataclass
from time import perf_counter

import httpx
from anthropic import Anthropic, AsyncAnthropic, DefaultAsyncHttpxClient
from loguru import logger
from openai import AsyncOpenAI, BadRequestError, OpenAI

from ..config import get_settings

# Anthropic 1.x 对客户端类型做严格检查，旧版 SDK 仍使用 httpx。
if issubclass(DefaultAsyncHttpxClient, httpx.AsyncClient):
    anthropic_http = httpx
else:
    import httpx2 as anthropic_http

_llm_instance = None


@dataclass
class LLMResponse:
    content: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    latency_ms: int = 0
    model: str = ""


class _LLM:
    def __init__(self, model: str, api_key: str, base_url: str, timeout: int):
        self.model = model
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        options = dict(api_key=api_key, base_url=self.base_url, timeout=timeout)
        if self.provider == "anthropic":
            sync_cls, async_cls, transport = Anthropic, AsyncAnthropic, anthropic_http
        else:
            sync_cls, async_cls, transport = OpenAI, AsyncOpenAI, httpx
        self._client = sync_cls(**options, http_client=transport.Client(timeout=timeout, trust_env=False))
        # 规划器控制超时重试次数，避免与 SDK 的自动重试叠加。
        self._async_client = async_cls(
            **options, max_retries=0, http_client=transport.AsyncClient(timeout=timeout, trust_env=False)
        )

    def __call__(self, messages, **kwargs) -> str:
        return self.invoke(messages, **kwargs)

    async def ainvoke_text(self, messages, **kwargs) -> str:
        return (await self.ainvoke(messages, **kwargs)).content


class AnthropicLLM(_LLM):
    provider = "anthropic"

    def _params(self, create, messages, **kwargs):
        system, turns = [], []
        for message in messages:
            role = message.get("role")
            content = message.get("content", "")
            if isinstance(content, list):
                content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
            if role == "system":
                system.append(str(content))
            elif role in ("user", "assistant"):
                turns.append({"role": role, "content": str(content)})

        kwargs.pop("response_format", None)
        stop = kwargs.pop("stop", None)
        if stop:
            kwargs["stop_sequences"] = [stop] if isinstance(stop, str) else stop
        if system:
            kwargs["system"] = "\n".join(system)
        kwargs.setdefault("model", self.model)
        kwargs.setdefault("temperature", 0.7)
        kwargs["max_tokens"] = kwargs.get("max_tokens") or 1024
        # 新版 Messages API 已移除采样参数，旧版仍按调用方设置传递。
        supported = inspect.signature(create).parameters
        for key in ("temperature", "top_p", "top_k"):
            if key not in supported:
                kwargs.pop(key, None)
        return dict(messages=turns, **{k: v for k, v in kwargs.items() if v is not None})

    @staticmethod
    def _text(response) -> str:
        return "".join(block.text for block in response.content if hasattr(block, "text"))

    def invoke(self, messages, **kwargs) -> str:
        create = self._client.messages.create
        return self._text(create(**self._params(create, messages, **kwargs)))

    async def ainvoke(self, messages, *, temperature=0.7, max_tokens=None, timeout=None,
                      response_format=None, **kwargs) -> LLMResponse:
        create = self._async_client.messages.create
        params = self._params(create, messages, temperature=temperature, max_tokens=max_tokens, timeout=timeout, **kwargs)
        started = perf_counter()
        response = await create(**params)
        usage = getattr(response, "usage", None)
        prompt = getattr(usage, "input_tokens", 0) or 0
        completion = getattr(usage, "output_tokens", 0) or 0
        return LLMResponse(
            content=self._text(response), prompt_tokens=prompt, completion_tokens=completion,
            total_tokens=prompt + completion, latency_ms=round((perf_counter() - started) * 1000),
            model=getattr(response, "model", None) or params["model"],
        )


class DirectOpenAILLM(_LLM):
    provider = "openai-compatible"

    def invoke(self, messages, **kwargs) -> str:
        kwargs.setdefault("model", self.model)
        kwargs.setdefault("temperature", 0.7)
        response = self._client.chat.completions.create(messages=messages, **kwargs)
        return response.choices[0].message.content or ""

    async def ainvoke(self, messages, *, temperature=0.7, max_tokens=None, timeout=None,
                      response_format=None, **kwargs) -> LLMResponse:
        params = dict(model=self.model, messages=messages, temperature=temperature)
        params.update(kwargs)
        if max_tokens is not None:
            params["max_tokens"] = max_tokens
        if timeout is not None:
            params["timeout"] = timeout
        if response_format is not None:
            params["response_format"] = response_format

        create = self._async_client.chat.completions.create
        started = perf_counter()
        try:
            response = await create(**params)
        except Exception as exc:
            message = str(exc).lower()
            unsupported = "response_format" in message and any(
                word in message for word in ("unsupported", "not supported", "unknown", "unexpected", "invalid")
            )
            if response_format is None or not (isinstance(exc, BadRequestError) or unsupported):
                raise
            logger.warning("Provider rejected response_format, retrying without it")
            params.pop("response_format")
            response = await create(**params)

        usage = getattr(response, "usage", None)
        prompt = getattr(usage, "prompt_tokens", 0) or 0
        completion = getattr(usage, "completion_tokens", 0) or 0
        return LLMResponse(
            content=response.choices[0].message.content or "",
            prompt_tokens=prompt, completion_tokens=completion,
            total_tokens=getattr(usage, "total_tokens", None) or prompt + completion,
            latency_ms=round((perf_counter() - started) * 1000),
            model=getattr(response, "model", None) or params["model"],
        )


def get_llm():
    """
    获取LLM实例(单例模式)

    支持 OpenAI-compatible 接口和 Anthropic Messages API。
    """
    global _llm_instance

    if _llm_instance is None:
        settings = get_settings()

        provider = (settings.llm_provider or os.getenv("LLM_PROVIDER") or "openai").lower()

        if provider == "anthropic":
            api_key = (
                settings.anthropic_api_key
                or os.getenv("ANTHROPIC_API_KEY")
                or os.getenv("CLAUDE_API_KEY")
                or settings.openai_api_key
                or os.getenv("LLM_API_KEY")
                or ""
            )
            base_url = (
                settings.anthropic_base_url
                or os.getenv("ANTHROPIC_BASE_URL")
                or os.getenv("CLAUDE_BASE_URL")
                or "https://api.anthropic.com"
            )
            model = (
                settings.anthropic_model
                or os.getenv("ANTHROPIC_MODEL")
                or os.getenv("CLAUDE_MODEL")
                or "claude-sonnet-4-20250514"
            )
            timeout = int(os.getenv("LLM_TIMEOUT", "60"))
            _llm_instance = AnthropicLLM(
                model=model,
                api_key=api_key,
                base_url=base_url,
                timeout=timeout,
            )
        else:
            api_key = (
                settings.openai_api_key
                or os.getenv("LLM_API_KEY")
                or os.getenv("OPENAI_API_KEY")
                or ""
            )
            base_url = (
                settings.openai_base_url
                or os.getenv("LLM_BASE_URL")
                or os.getenv("OPENAI_BASE_URL")
                or "https://api.openai.com/v1"
            )
            model = (
                settings.openai_model
                or os.getenv("LLM_MODEL_ID")
                or os.getenv("OPENAI_MODEL")
                or "gpt-4"
            )
            timeout = int(os.getenv("LLM_TIMEOUT", "60"))

            _llm_instance = DirectOpenAILLM(
                model=model,
                api_key=api_key,
                base_url=base_url,
                timeout=timeout,
            )

        logger.info("LLM initialized provider={} model={}", _llm_instance.provider, _llm_instance.model)

    return _llm_instance


def reset_llm():
    """重置LLM实例(用于测试或重新配置)"""
    global _llm_instance
    _llm_instance = None
