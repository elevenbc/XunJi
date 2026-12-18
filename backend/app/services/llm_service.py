"""LLM服务模块"""

import os

import httpx
from openai import OpenAI
from ..config import get_settings

try:
    from anthropic import Anthropic
except ImportError:  # pragma: no cover
    Anthropic = None

# 全局LLM实例
_llm_instance = None


def _clear_system_proxy_env() -> None:
    """清理系统级代理环境变量，避免 LLM / 其他非 Google 服务误继承代理配置。"""
    for key in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
    ):
        os.environ.pop(key, None)


class AnthropicLLM:
    """Anthropic Messages API 适配器。"""

    def __init__(self, model: str, api_key: str, base_url: str, timeout: int):
        if Anthropic is None:
            raise RuntimeError("anthropic 包未安装，请在 backend/requirements.txt 中加入 anthropic")

        self.provider = "anthropic"
        self.model = model
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._client = Anthropic(
            api_key=self.api_key,
            base_url=self.base_url,
            timeout=self.timeout,
            default_headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            },
        )

    def invoke(self, messages, **kwargs):
        """兼容 HelloAgentsLLM 的核心接口，返回纯文本内容。"""
        system_prompt = ""
        anthropic_messages = []
        for message in messages:
            role = message.get("role")
            content = message.get("content", "")
            if isinstance(content, list):
                content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
            if role == "system":
                system_prompt = str(content)
                continue
            if role in ("user", "assistant"):
                anthropic_messages.append({"role": role, "content": str(content)})

        request_kwargs = {
            "model": kwargs.get("model", self.model),
            "messages": anthropic_messages,
            "max_tokens": kwargs.get("max_tokens") or 1024,
            "temperature": kwargs.get("temperature", 0.7),
        }
        if kwargs.get("top_p") is not None:
            request_kwargs["top_p"] = kwargs.get("top_p")
        if kwargs.get("stop") is not None:
            request_kwargs["stop_sequences"] = kwargs.get("stop")
        if system_prompt:
            request_kwargs["system"] = system_prompt

        response = self._client.messages.create(**request_kwargs)
        return "".join(block.text for block in getattr(response, "content", []) if hasattr(block, "text"))

    def __call__(self, messages, **kwargs):
        return self.invoke(messages, **kwargs)


class DirectOpenAILLM:
    """轻量 LLM 适配器，避免 HelloAgentsLLM 构造阶段自动继承系统代理。"""

    def __init__(self, model: str, api_key: str, base_url: str, timeout: int):
        self.provider = "openai-compatible"
        self.model = model
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._client = OpenAI(
            api_key=self.api_key,
            base_url=self.base_url,
            timeout=self.timeout,
            http_client=httpx.Client(
                timeout=self.timeout,
                trust_env=False,
            ),
            default_headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            }
        )

    def invoke(self, messages, **kwargs):
        """兼容 HelloAgentsLLM 的核心接口，返回纯文本内容。"""
        response = self._client.chat.completions.create(
            model=kwargs.get("model", self.model),
            messages=messages,
            temperature=kwargs.get("temperature", 0.7),
            max_tokens=kwargs.get("max_tokens"),
            top_p=kwargs.get("top_p"),
            stop=kwargs.get("stop"),
        )
        choice = response.choices[0]
        content = getattr(choice.message, "content", None) or ""
        return content

    def __call__(self, messages, **kwargs):
        return self.invoke(messages, **kwargs)


def get_llm():
    """
    获取LLM实例(单例模式)

    支持 OpenAI-compatible 接口和 Anthropic Messages API。
    """
    global _llm_instance

    if _llm_instance is None:
        settings = get_settings()
        _clear_system_proxy_env()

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

        print("LLM service initialized successfully")
        print(f"   Provider: {_llm_instance.provider}")
        print(f"   Model: {_llm_instance.model}")

    return _llm_instance


def reset_llm():
    """重置LLM实例(用于测试或重新配置)"""
    global _llm_instance
    _llm_instance = None

