"""AI 行程问答路由"""

from loguru import logger
from fastapi import APIRouter, Depends, HTTPException
from pydantic import ValidationError
from ...models.schemas import CopilotRequest, CopilotResponse, TripChatRequest, TripChatResponse
from ...services.chat_service import chat_with_trip_context
from ...services.copilot_service import get_optional_repository, run_copilot
from ...storage.knowledge_repository import KnowledgeRepository

router = APIRouter(prefix="/chat", tags=["AI问答"])


@router.post("", response_model=TripChatResponse, summary="行程智能问答")
@router.post(
    "/ask",
    response_model=TripChatResponse,
    summary="行程智能问答",
    description="根据当前旅行计划上下文,回答用户关于行程的问题"
)
async def ask_about_trip(request: TripChatRequest):
    """
    AI 行程问答

    Args:
        request: 包含用户提问、旅行计划上下文和历史对话

    Returns:
        AI 回复
    """
    try:
        logger.debug("收到行程问答")

        # 将 history 转换为 dict 列表
        history = [{"role": m.role, "content": m.content} for m in (request.history or [])]

        reply = await chat_with_trip_context(
            message=request.message,
            trip_plan_dict=request.trip_plan,
            history=history,
        )

        logger.debug("行程问答完成")

        return TripChatResponse(
            success=True,
            reply=reply,
        )

    except Exception as e:
        logger.exception("行程问答失败")
        raise HTTPException(
            status_code=500,
            detail=f"AI问答服务异常: {str(e)}"
        )


@router.post("/copilot", response_model=CopilotResponse, summary="寻迹 AI 伴游与行程改动预览")
async def copilot(
    request: CopilotRequest, repository: KnowledgeRepository | None = Depends(get_optional_repository),
):
    try:
        return await run_copilot(
            message=request.message, trip_plan_dict=request.trip_plan,
            history=[turn.model_dump() for turn in request.history], repository=repository,
        )
    except ValidationError as exc:
        raise HTTPException(422, detail="行程草稿格式不正确，请检查后重试。") from exc
    except Exception as exc:
        logger.exception("AI 伴游调用失败")
        raise HTTPException(502, detail="AI 伴游暂时不可用，请稍后重试。") from exc
