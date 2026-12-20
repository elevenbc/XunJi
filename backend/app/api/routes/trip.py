"""旅行规划 API 路由，支持 WebSocket、SSE 和轮询。"""

import asyncio
import json
import os
import uuid
from contextlib import aclosing
from time import perf_counter

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from loguru import logger

from ...agents.trip_planner_agent import get_trip_planner_agent
from ...models.schemas import ImpactRequest, TripDayRequest, TripPlan, TripPlanResponse, TripRequest, TripSaveRequest
from ...planner.route_optimizer import optimize_plan_routes
from ...planner.review import PlanningState
from ...planner.comparison import Checkpoint, PendingChoice, RouteChoice, clear_comparison, resume_comparison
from ...planner.supervisor import Supervisor
from ...planner.geo_verify import plan_mode
from ...services.domestic_trip_service import DomesticMapClient, check_day, check_days, check_plan, recalculate_budget
from ...services.knowledge_graph_service import build_knowledge_graph
from ...services.decisions import ensure_visits, reconcile_visits
from ...services.task_manager import TripTaskManager
from ...services.xhs_service import XHSCookieExpiredError
from ...storage.trip_repository import RevisionConflict


task_manager = TripTaskManager()
_confirming: set[str] = set()


router = APIRouter(prefix="/trip", tags=["旅行规划"])


@router.post(
    "/plan",
    summary="提交旅行规划任务",
    description="异步提交旅行规划请求，立即返回 task_id；可通过 WebSocket 或 /trip/status/{task_id} 获取执行状态",
)
async def plan_trip(request: TripRequest):
    """提交旅行规划任务（立即返回 task_id）。"""
    task_id = uuid.uuid4().hex if request.compare_routes else str(uuid.uuid4())[:8]
    task_manager.create_task(task_id, request_payload=request.model_dump(mode="json"))
    logger.info("收到旅行规划请求 {}", task_id)

    task_manager.update_task(
        task_id,
        status="processing",
        stage="submitted",
        progress=5,
        message="任务已提交，正在初始化流程...",
    )

    # 启动后台任务
    asyncio.create_task(_run_trip_planning(task_id, request))

    return {
        "task_id": task_id,
        "plan_id": task_id,
        "status": "processing",
        "ws_url": f"/api/trip/ws/{task_id}",
        "message": f"任务已提交，可通过 WebSocket /api/trip/ws/{task_id} 实时订阅状态",
    }


async def _save_preferences_after_trip(user_id: str, request: TripRequest, trip_plan) -> None:
    """行程生成成功后，异步提取用户偏好并写入记忆库（失败不影响主流程）"""
    try:
        from ...memory import MemoryManager, PreferenceExtractor

        user_query = (
            f"城市: {request.city}; "
            f"偏好: {', '.join(request.preferences) if request.preferences else '无'}; "
            f"额外要求: {request.free_text_input or '无'}"
        )
        if hasattr(trip_plan, "model_dump"):
            trip_content = json.dumps(trip_plan.model_dump(mode="json", exclude={"decisions", "planning_report"}),
                                      ensure_ascii=False)
        else:
            trip_content = str(trip_plan)

        extractor = PreferenceExtractor()
        prefs = await extractor.extract_preferences(user_query, trip_content)
        mm = MemoryManager.get_instance()
        for content, score in prefs:
            await mm.add_memory(user_id, content, source="implicit", init_weight=score)
        logger.info("偏好记忆已更新，新增/合并 {} 条", len(prefs))
    except Exception as e:
        logger.warning("偏好记忆提取失败: {}", e)


async def _complete(task_id, request, plan, checkpoint=None, *, confirming=False):
    result = TripPlanResponse(
        success=True, message="旅行计划生成成功", plan_id=task_id, data=plan,
        graph_data=build_knowledge_graph(plan, language=request.language or "zh"),
    )
    task_manager.update_task(task_id, status="completed", stage="completed", progress=100,
                             message=result.message, result=result, strict=bool(checkpoint),
                             expected_status="waiting" if confirming else None)
    user_id = (request.user_id or "").strip()
    if user_id and os.getenv("ENABLE_USER_MEMORY", "false").lower() == "true":
        asyncio.create_task(_save_preferences_after_trip(user_id, request, plan))
    if checkpoint:
        try:
            await clear_comparison(checkpoint)
        except Exception:
            logger.warning("无法清理路线检查点 {}", task_id)
    return result


@router.post("/tasks/{task_id}/choice", response_model=TripPlanResponse, summary="确认路线并继续规划")
async def choose_route(task_id: str, choice: RouteChoice):
    task = task_manager.repository.get_task(task_id)
    if task is None:
        raise HTTPException(404, "任务不存在")
    if task["status"] != "waiting" or task["is_preview"] or task_id in _confirming:
        raise HTTPException(409, "当前任务无需重复确认，请刷新查看进度。")
    _confirming.add(task_id)
    try:
        checkpoint = Checkpoint(task_manager.repository.db_path, task_id)
        request = TripRequest.model_validate(task["request_payload"])
        try:
            plan = await resume_comparison(checkpoint, choice.route_id, check_plan)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return await _complete(task_id, request, plan, checkpoint, confirming=True)
    except RevisionConflict as exc:
        raise HTTPException(409, "任务已更新，请刷新查看已保存的行程。") from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("确认行程失败 {}", task_id)
        raise HTTPException(503, "暂时无法完成确认，已保留路线，请稍后重试刚才选择的方案。") from exc
    finally:
        _confirming.discard(task_id)


async def _run_trip_planning(task_id: str, request: TripRequest):
    """后台执行旅行规划并推送进度。"""
    try:
        task_manager.update_task(
            task_id,
            status="processing",
            stage="initializing",
            progress=10,
            message="正在初始化国内行程规划服务...",
        )
        agent = get_trip_planner_agent()

        async def progress_callback(stage: str, message: str, progress: int) -> None:
            task_manager.update_task(
                task_id,
                status="processing",
                stage=stage,
                progress=progress,
                message=message,
            )

        checkpoint = Checkpoint(task_manager.repository.db_path, task_id) if request.compare_routes else None
        options = {"checkpoint": checkpoint} if checkpoint else {}
        trip_plan = await agent.plan_trip(request, progress_callback=progress_callback, **options)
        if isinstance(trip_plan, PendingChoice):
            task_manager.update_task(task_id, status="waiting", stage="route_choice", progress=94,
                                     message="两条路线已准备好，请选择要保存的安排。",
                                     result=trip_plan.payload, strict=True)
            return

        task_manager.update_task(task_id, status="processing", stage="graph_building", progress=95,
                                 message="正在构建知识图谱...")
        await _complete(task_id, request, trip_plan, checkpoint)

    except Exception as e:
        if isinstance(e, XHSCookieExpiredError):
            error_msg = f"【认证失败】{e} 也可清空 Cookie 并保存，使用本地知识库或高德规划。"
            logger.warning("旅行规划任务 {} 失败 {}", task_id, error_msg)
        else:
            logger.exception("旅行规划任务 {} 失败", task_id)
            error_msg = str(e)

        task_manager.update_task(
            task_id,
            status="failed",
            stage="failed",
            progress=100,
            message=error_msg,
            error=error_msg,
        )


def _saved_plan(plan_id: str, expected_revision: int) -> tuple[dict, TripPlanResponse]:
    task = task_manager.get_plan_task(plan_id)
    if task is None:
        raise HTTPException(status_code=404, detail="未找到已完成的旅行计划")
    saved = TripPlanResponse.model_validate(task["result"])
    if saved.revision != expected_revision:
        raise HTTPException(status_code=409, detail="行程已在其他页面更新，请重新打开最新行程后再编辑。")
    return task, saved


def _validate_draft(plan: TripPlan, saved: TripPlan) -> None:
    if not 1 <= len(plan.days) <= 30 or len(plan.days) != len(saved.days):
        raise HTTPException(status_code=422, detail="本次编辑只支持调整已有日期内的景点安排。")
    if (plan.city, plan.start_date, plan.end_date) != (saved.city, saved.start_date, saved.end_date):
        raise HTTPException(status_code=422, detail="编辑时不能更改目的地和旅行日期，请新建计划。")
    for day, previous in zip(plan.days, saved.days):
        if (day.date, day.day_index, day.city) != (previous.date, previous.day_index, previous.city):
            raise HTTPException(status_code=422, detail="编辑时不能更改每日日期、城市和编号。")
        minimum = 0 if day.is_transfer_day or day.day_type in ("transfer", "arrival", "departure", "rest") else 1
        if not minimum <= len(day.attractions) <= 20:
            raise HTTPException(status_code=422, detail=f"当天请保留 {minimum} 至 20 个景点。")
        if any(not 1 <= a.visit_duration <= 1440 for a in day.attractions):
            raise HTTPException(status_code=422, detail="景点游览时长需要在 1 至 1440 分钟内。")
        try:
            from datetime import date
            date.fromisoformat(day.date)
        except ValueError:
            raise HTTPException(status_code=422, detail="行程日期格式无效")


def _plan_response(plan: TripPlan, plan_id: str, revision: int, language: str = "zh") -> TripPlanResponse:
    ensure_visits(plan, preserve_legacy=True)
    return TripPlanResponse(success=True, message="行程已更新", plan_id=plan_id, data=plan,
        revision=revision, graph_data=build_knowledge_graph(plan, language=language))


@router.post("/plans/{plan_id}/check-day", response_model=TripPlanResponse, summary="检查单日行程并纠正疑似错位的景点")
async def check_trip_day(plan_id: str, request: TripDayRequest):
    task, saved = _saved_plan(plan_id, request.expected_revision)
    _validate_draft(request.plan, saved.data)
    if request.day_index >= len(request.plan.days):
        raise HTTPException(status_code=422, detail="所选日期不存在")
    plan = await check_plan(request.plan, request.day_index)
    _saved_plan(plan_id, request.expected_revision)
    language = (task.get("request_payload") or {}).get("language", "zh")
    return _plan_response(plan, plan_id, saved.revision, language)


@router.post("/plans/{plan_id}/check-impact", response_model=TripPlanResponse, summary="一次复核受影响的日期，不保存")
async def check_impact(plan_id: str, request: ImpactRequest):
    task, saved = _saved_plan(plan_id, request.expected_revision)
    _validate_draft(request.plan, saved.data)
    if any(i < 0 or i >= len(request.plan.days) for i in request.day_indices):
        raise HTTPException(422, "受影响日期不存在")
    draft = request.plan.model_copy(deep=True)
    reconcile_visits(draft, saved.data)
    draft.decisions = task_manager.verified_records(plan_id, saved, draft)
    draft.planning_report = saved.data.planning_report
    async with DomesticMapClient() as maps:
        plan = await check_days(draft, sorted(set(request.day_indices)), maps)
    recalculate_budget(plan)
    _saved_plan(plan_id, request.expected_revision)
    return _plan_response(plan, plan_id, saved.revision, (task.get("request_payload") or {}).get("language", "zh"))


@router.post("/plans/{plan_id}/repair-preview", response_model=TripPlanResponse, summary="预览时间冲突修复，不保存")
async def preview_repair(plan_id: str, request: TripDayRequest):
    task, saved = _saved_plan(plan_id, request.expected_revision)
    _validate_draft(request.plan, saved.data)
    if request.day_index >= len(request.plan.days):
        raise HTTPException(status_code=422, detail="所选日期不存在")
    state = PlanningState(request.plan.model_copy(deep=True), perf_counter() + 60)
    reconcile_visits(state.plan, saved.data, preview=True)
    state.plan.decisions = task_manager.verified_records(plan_id, saved, state.plan)
    previous_count = len(state.plan.decisions)
    async with DomesticMapClient() as maps:
        candidate = await Supervisor().run(state, maps, preview_day=request.day_index)
    _saved_plan(plan_id, request.expected_revision)
    if not state.changes:
        return TripPlanResponse(success=True, plan_id=plan_id, revision=saved.revision,
                                message="暂未找到经核验且可改善行程的调整，已保留原安排。")
    for record in candidate.decisions[previous_count:]:
        record.revision = saved.revision + 1
        if task.get("plan_id") == plan_id:
            task_manager.remember_repair(plan_id, saved.revision, record)
    language = (task.get("request_payload") or {}).get("language", "zh")
    result = _plan_response(candidate, plan_id, saved.revision, language)
    result.message = "；".join(state.changes)
    return result


@router.post("/plans/{plan_id}/optimize-route", response_model=TripPlanResponse, summary="预览减少折返后的行程")
async def optimize_trip_route(plan_id: str, request: TripSaveRequest):
    task, saved = _saved_plan(plan_id, request.expected_revision)
    _validate_draft(request.plan, saved.data)
    optimized, stats = optimize_plan_routes(request.plan)
    optimized = await check_plan(optimized)
    recalculate_budget(optimized)
    _saved_plan(plan_id, request.expected_revision)
    language = (task.get("request_payload") or {}).get("language", "zh")
    result = _plan_response(optimized, plan_id, saved.revision, language)
    result.message = (f"已优化路线顺序，预计减少折返 {stats['saved_km']:.1f} km（保存后生效）"
                      if stats["saved_km"] > 0 else "当前路线已较顺路，无需调整")
    return result


@router.put("/plans/{plan_id}", response_model=TripPlanResponse, summary="保存编辑后的旅行计划")
async def save_trip_plan(plan_id: str, request: TripSaveRequest):
    task, saved = _saved_plan(plan_id, request.expected_revision)
    _validate_draft(request.plan, saved.data)
    plan = request.plan.model_copy(deep=True)
    plan.planning_report = saved.data.planning_report
    plan.planning_brief = saved.data.planning_brief
    plan.decisions = task_manager.verified_records(plan_id, saved, plan)
    reconcile_visits(plan, saved.data)
    # 只查询内容有变化的日期；不信任客户端的“已检查”标志。
    async with DomesticMapClient() as maps:
        maps.route_mode = plan_mode(plan)
        for index, (day, previous) in enumerate(zip(plan.days, saved.data.days)):
            prior = plan.days[index-1] if index else None
            ignore_ids = {"attractions": {"__all__": {"visit_id"}}}
            if (day.model_dump(exclude=ignore_ids) != previous.model_dump(exclude=ignore_ids)
                    or (prior and prior.hotel != saved.data.days[index-1].hotel)):
                context = {"previous": prior} if prior and (prior.hotel or prior.overnight_zone) else {}
                plan.days[index] = await check_day(day, day.city or plan.city, maps, **context)
    recalculate_budget(plan)
    _saved_plan(plan_id, request.expected_revision)
    language = (task.get("request_payload") or {}).get("language", "zh")
    result = _plan_response(plan, plan_id, saved.revision + 1, language)
    try:
        task_manager.save_plan_revision(plan_id, result)
    except RevisionConflict:
        raise HTTPException(status_code=409, detail="行程已在其他页面更新，请重新打开最新行程后再编辑。")
    except Exception:
        raise HTTPException(status_code=500, detail="保存失败，原行程已保留，请稍后重试。")
    return result


async def _run_day_replanning(task_id: str, plan_id: str, request: TripDayRequest, language: str):
    try:
        from ...services.day_replanner import replan_day
        task_manager.update_task(task_id, stage="planning", progress=20, message="正在重规划当天未锁定的景点...")
        plan = await replan_day(request.plan, request.day_index, request.instruction)
        ensure_visits(plan)
        _saved_plan(plan_id, request.expected_revision)
        result = _plan_response(plan, plan_id, request.expected_revision, language)
        task_manager.update_task(task_id, status="completed", stage="completed", progress=100,
            message="单日重规划完成，保存后生效", result=result)
    except Exception as error:
        detail = error.detail if isinstance(error, HTTPException) else "单日重规划失败，原行程已保留。请检查服务配置后重试。"
        if isinstance(error, XHSCookieExpiredError):
            detail = f"【认证失败】{error}"
        task_manager.update_task(task_id, status="failed", stage="failed", progress=100, message=detail, error=detail)


@router.post("/plans/{plan_id}/replan-day", summary="异步重规划国内单日景点")
async def replan_trip_day(plan_id: str, request: TripDayRequest):
    task, saved = _saved_plan(plan_id, request.expected_revision)
    _validate_draft(request.plan, saved.data)
    if request.day_index >= len(request.plan.days):
        raise HTTPException(status_code=422, detail="所选日期不存在")
    if all(a.locked for a in request.plan.days[request.day_index].attractions):
        raise HTTPException(status_code=422, detail="当天景点已全部锁定，请先解锁需要替换的景点。")
    task_id = uuid.uuid4().hex[:8]
    task_manager.create_task(task_id, plan_id=plan_id, is_preview=True)
    language = (task.get("request_payload") or {}).get("language", "zh")
    asyncio.create_task(_run_day_replanning(task_id, plan_id, request, language))
    return {"task_id": task_id, "plan_id": plan_id, "status": "processing", "ws_url": f"/api/trip/ws/{task_id}"}


@router.websocket("/ws/{task_id}")
async def trip_task_ws(websocket: WebSocket, task_id: str):
    """WebSocket 订阅任务状态。"""
    await websocket.accept()
    task = task_manager.get_task(task_id)
    if not task:
        await websocket.send_json(
            {
                "task_id": task_id,
                "plan_id": task_id,
                "status": "failed",
                "stage": "failed",
                "progress": 100,
                "message": "任务不存在",
                "error": "任务不存在",
            }
        )
        await websocket.close(code=1008)
        return

    try:
        async with aclosing(task_manager.events(task_id)) as events:
            async for event in events:
                await websocket.send_json(event)
    except WebSocketDisconnect:
        pass
    finally:
        try:
            await websocket.close()
        except RuntimeError:
            pass


@router.get("/stream/{task_id}", summary="通过 SSE 订阅任务状态", response_class=StreamingResponse)
async def stream_task(task_id: str):
    if task_manager.get_task(task_id) is None:
        raise HTTPException(status_code=404, detail="任务不存在")

    async def stream():
        async with aclosing(task_manager.events(task_id)) as events:
            async for event in events:
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/plans/{plan_id}/revisions", summary="查询旅行计划的历史版本")
async def list_plan_revisions(plan_id: str):
    return {"plan_id": plan_id, "items": task_manager.list_revisions(plan_id)}


@router.get("/plans/{plan_id}/revisions/{revision}", response_model=TripPlanResponse,
            summary="查看旅行计划的历史版本")
async def get_plan_revision(plan_id: str, revision: int):
    snapshot = task_manager.get_revision(plan_id, revision)
    if snapshot is None:
        raise HTTPException(status_code=404, detail="未找到该版本的旅行计划")
    return TripPlanResponse(
        success=True, plan_id=plan_id, revision=snapshot["revision"],
        data=snapshot["plan"], graph_data=snapshot["graph_data"],
        message=snapshot["change_summary"],
    )


@router.get(
    "/history",
    summary="最近历史计划",
    description="返回最近成功生成的旅行计划摘要，供首页快速找回历史计划",
)
async def get_trip_history(limit: int = 10):
    """查询最近的历史计划摘要。"""
    safe_limit = max(1, min(int(limit or 10), 50))
    return {
        "items": task_manager.list_history(safe_limit),
    }


@router.get(
    "/status/{task_id}",
    summary="查询任务状态",
    description="轮询旅行规划任务的执行状态和结果（兼容旧客户端）",
)
async def get_task_status(task_id: str):
    """查询任务执行状态。"""
    task = task_manager.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")

    if task["status"] == "waiting":
        return task_manager.build_event(task_id, task)
    if task["status"] == "completed":
        return {
            "task_id": task_id,
            "plan_id": task.get("plan_id", task_id),
            "status": "completed",
            "result": task.get("result"),
        }
    if task["status"] == "failed":
        return {
            "task_id": task_id,
            "plan_id": task.get("plan_id", task_id),
            "status": "failed",
            "error": task.get("error", ""),
            "request_payload": task.get("request_payload"),
        }
    return {
        "task_id": task_id,
        "plan_id": task.get("plan_id", task_id),
        "status": "processing",
        "stage": task.get("stage", ""),
        "progress": task.get("progress", 0),
        "progress_text": task.get("message", "处理中..."),
    }


@router.get(
    "/health",
    summary="健康检查",
    description="检查旅行规划服务是否正常",
)
async def health_check():
    """健康检查。"""
    return {
        "status": "healthy",
        "service": "trip-planner",
        "engine": "domestic-planner-pipeline",
        "provider": "amap",
    }
