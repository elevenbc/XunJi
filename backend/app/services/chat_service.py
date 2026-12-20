"""使用统一的 LLM 接口回答行程问题。"""

import asyncio
import json

from loguru import logger

from .llm_service import get_llm

MISSING_KEY = "抱歉，AI 服务尚未配置 API Key，请先在设置页面中完成配置。"
SYSTEM_PROMPT = """你是一个专业且贴心的私人旅行管家「寻迹 AI 伴游」。

你当前正在为用户提供关于一份 **已生成的旅行计划** 的答疑服务。
用户可能会问你关于行程中的景点、酒店、餐饮、天气、交通、门票、费用等任何细节问题。

请根据下方提供的【当前旅行计划】JSON 上下文来回答用户的问题。
回答规则：
1. 如果行程数据中包含相关信息，请精确引用并给出详细回答。
2. 如果行程数据中没有明确信息，可以基于常识进行合理推断，但需说明"行程中未提供该信息，以下是建议"。
3. 回答要有温度、条理清晰，适当使用 emoji 增加亲切感 🌟。
4. 回答尽量简洁，控制在200字以内，除非用户要求详细展开。
5. 使用中文回答。"""


def chat_messages(system: str, plan: dict, history: list[dict] | None, message: str) -> list[dict]:
    # Historical evidence includes earlier arrangements. Keep chat grounded in the current draft.
    plan = {key: value for key, value in plan.items() if key not in {"decisions", "planning_report"}}
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": "【当前旅行计划】\n" + json.dumps(plan, ensure_ascii=False)},
        *({"role": turn["role"], "content": turn["content"]} for turn in history or []
          if turn.get("role") in ("user", "assistant") and isinstance(turn.get("content"), str)),
        {"role": "user", "content": message},
    ]


async def invoke_text(llm, messages: list[dict], **kwargs) -> str:
    if "response_format" not in kwargs and hasattr(llm, "ainvoke_text"):
        result = await llm.ainvoke_text(messages, **kwargs)
    elif hasattr(llm, "ainvoke"):
        result = await llm.ainvoke(messages, **kwargs)
    else:
        result = await asyncio.to_thread(llm.invoke, messages, **kwargs)
    return (result if isinstance(result, str) else result.content).strip()


async def chat_with_trip_context(
    message: str, trip_plan_dict: dict, history: list[dict] | None = None,
) -> str:
    try:
        llm = get_llm()
        if getattr(llm, "api_key", None) == "":
            return MISSING_KEY
        messages = chat_messages(SYSTEM_PROMPT, trip_plan_dict, history, message)
        return await invoke_text(llm, messages, temperature=0.7, max_tokens=1024)
    except Exception:
        logger.exception("行程问答调用异常")
        return "抱歉，AI 服务暂时不可用，请稍后重试。"
