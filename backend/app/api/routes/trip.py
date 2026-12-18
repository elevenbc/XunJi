"""旅行规划 API 路由 - WebSocket 同步 + 轮询兼容模式"""

import asyncio
import json
import os
import re
import traceback
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect

from ...agents.trip_planner_agent import get_trip_planner_agent
from ...models.schemas import TripDayRequest, TripPlan, TripPlanResponse, TripRequest, TripSaveRequest
from ...services.knowledge_graph_service import build_knowledge_graph
from ...services.domestic_trip_service import DomesticMapClient, check_day, check_plan, recalculate_budget

router = APIRouter(prefix="/trip", tags=["旅行规划"])

# 内存任务存储（单实例部署足够）
_tasks: Dict[str, Dict[str, Any]] = {}
_FINAL_TASK_STATUS = {"completed", "failed"}
_TASKS_DATA_DIR = Path(__file__).resolve().parents[3] / "data" / "trip_tasks"


def _create_task_state(task_id: str) -> Dict[str, Any]:
    """初始化任务状态。"""
    return {
        "task_id": task_id,
        "plan_id": task_id,
        "status": "processing",
        "stage": "submitted",
        "progress": 0,
        "message": "任务已提交，等待执行...",
        "result": None,
        "error": None,
        "request_payload": None,
        "subscribers": [],  # list[asyncio.Queue]
    }


def _serialize_result(result: Any) -> Any:
    if result is None:
        return None
    if hasattr(result, "model_dump"):
        return result.model_dump(mode="json")
    return result


def _task_file_path(task_id: str) -> Path:
    """获取任务持久化文件路径。"""
    return _TASKS_DATA_DIR / f"{task_id}.json"


def _normalize_loaded_task(task_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    """将磁盘中的任务结构恢复为内存可用格式。"""
    task = _create_task_state(task_id)
    task.update(
        {
            "plan_id": payload.get("plan_id", task_id),
            "status": payload.get("status", "failed"),
            "stage": payload.get("stage", "failed"),
            "progress": payload.get("progress", 100),
            "message": payload.get("message", ""),
            "result": payload.get("result"),
            "error": payload.get("error"),
            "request_payload": payload.get("request_payload"),
            "is_preview": payload.get("is_preview", False),
        }
    )
    task["subscribers"] = []

    # 服务重启后，处理中任务无法恢复执行，直接标记为失败，避免前端无限等待。
    if task["status"] not in _FINAL_TASK_STATUS:
        task["status"] = "failed"
        task["stage"] = "failed"
        task["progress"] = 100
        task["error"] = "服务已重启，未完成的旅行规划任务无法恢复，请重新生成。"
        task["message"] = task["error"]

    return task


def _persist_task_state(task_id: str, task: Dict[str, Any], *, strict: bool = False) -> None:
    """将任务状态持久化到本地 JSON 文件。"""
    try:
        _TASKS_DATA_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            "task_id": task_id,
            "plan_id": task.get("plan_id", task_id),
            "status": task.get("status", "processing"),
            "stage": task.get("stage", ""),
            "progress": task.get("progress", 0),
            "message": task.get("message", ""),
            "result": _serialize_result(task.get("result")),
            "error": task.get("error"),
            "request_payload": task.get("request_payload"),
            "is_preview": task.get("is_preview", False),
        }
        target = _task_file_path(task_id)
        tmp = target.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        tmp.replace(target)
    except Exception as e:
        print(f"⚠️  持久化任务 {task_id} 失败: {e}")
        if strict:
            raise


def _load_task_from_disk(task_id: str) -> Dict[str, Any] | None:
    """从磁盘加载单个任务。"""
    path = _task_file_path(task_id)
    if not path.exists():
        return None

    try:
        with open(path, "r", encoding="utf-8") as f:
            payload = json.load(f)
        if not isinstance(payload, dict):
            return None
        task = _normalize_loaded_task(task_id, payload)
        _tasks[task_id] = task
        return task
    except Exception as e:
        print(f"⚠️  读取任务 {task_id} 失败: {e}")
        return None


def _load_persisted_tasks() -> None:
    """服务启动时预加载历史任务。"""
    if not _TASKS_DATA_DIR.exists():
        return

    loaded = 0
    for path in sorted(_TASKS_DATA_DIR.glob("*.json")):
        try:
            with open(path, "r", encoding="utf-8") as f:
                payload = json.load(f)
            if not isinstance(payload, dict):
                continue
            task_id = str(payload.get("task_id") or path.stem)
            _tasks[task_id] = _normalize_loaded_task(task_id, payload)
            loaded += 1
        except Exception as e:
            print(f"⚠️  加载历史任务 {path.name} 失败: {e}")

    if loaded:
        print(f"📦 已加载 {loaded} 个持久化旅行任务")


def _get_task(task_id: str) -> Dict[str, Any] | None:
    """优先从内存读取任务，不存在时回退到磁盘。"""
    if not re.fullmatch(r"[a-f0-9]{8}", task_id):
        return None
    return _tasks.get(task_id) or _load_task_from_disk(task_id)


def _build_history_item(task_id: str, payload: Dict[str, Any], updated_at: str) -> Dict[str, Any] | None:
    """从持久化任务中提取首页历史列表所需的摘要。"""
    if payload.get("status") != "completed" or payload.get("is_preview"):
        return None

    result = payload.get("result") or {}
    plan = result.get("data") or {}
    request_payload = payload.get("request_payload") or {}

    city = plan.get("city") or request_payload.get("city") or ""
    cities = plan.get("cities") or []
    start_date = plan.get("start_date") or request_payload.get("start_date") or ""
    end_date = plan.get("end_date") or request_payload.get("end_date") or ""
    days = plan.get("days") or []
    travel_days = request_payload.get("travel_days") or (len(days) if isinstance(days, list) else 0)
    overall_suggestions = plan.get("overall_suggestions") or result.get("message") or ""

    if not city and not cities:
        return None

    # 多城市时 city 显示为 "北京 → 西安" 形式
    display_city = ' → '.join(cities) if len(cities) > 1 else city

    return {
        "plan_id": payload.get("plan_id", task_id),
        "task_id": task_id,
        "city": display_city,
        "cities": cities,
        "start_date": start_date,
        "end_date": end_date,
        "travel_days": travel_days,
        "updated_at": updated_at,
        "overall_suggestions": overall_suggestions,
    }


def _load_history_items(limit: int = 10) -> list[Dict[str, Any]]:
    """按最近更新时间返回已完成的历史计划摘要。"""
    if not _TASKS_DATA_DIR.exists():
        return []

    items: list[Dict[str, Any]] = []
    for path in sorted(_TASKS_DATA_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            with open(path, "r", encoding="utf-8") as f:
                payload = json.load(f)
            if not isinstance(payload, dict):
                continue
            updated_at = datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds")
            item = _build_history_item(str(payload.get("task_id") or path.stem), payload, updated_at)
            if item:
                items.append(item)
            if len(items) >= limit:
                break
        except Exception as e:
            print(f"⚠️  读取历史任务 {path.name} 失败: {e}")

    return items


def _build_task_event(task_id: str, task: Dict[str, Any], include_result: bool = True) -> Dict[str, Any]:
    """从任务状态构建对前端可消费的事件对象。"""
    event = {
        "task_id": task_id,
        "plan_id": task.get("plan_id", task_id),
        "status": task.get("status", "processing"),
        "stage": task.get("stage", ""),
        "progress": task.get("progress", 0),
        "message": task.get("message", ""),
    }
    if task.get("error"):
        event["error"] = task["error"]
    if task.get("status") == "failed" and task.get("request_payload") is not None:
        event["request_payload"] = task["request_payload"]
    if include_result and task.get("result") is not None:
        event["result"] = _serialize_result(task["result"])
    return event


def _broadcast_task_event(task_id: str, event: Dict[str, Any]) -> None:
    """将任务事件广播给当前所有 WebSocket 订阅者。"""
    task = _tasks.get(task_id)
    if not task:
        return

    dead_queues = []
    for queue in task.get("subscribers", []):
        try:
            queue.put_nowait(event)
        except Exception:
            dead_queues.append(queue)

    if dead_queues:
        task["subscribers"] = [q for q in task.get("subscribers", []) if q not in dead_queues]


async def _update_task_state(
    task_id: str,
    *,
    status: str | None = None,
    stage: str | None = None,
    progress: int | None = None,
    message: str | None = None,
    result: Any = None,
    error: str | None = None,
) -> None:
    """更新任务状态并广播事件。"""
    task = _tasks.get(task_id)
    if not task:
        return

    if status is not None:
        task["status"] = status
    if stage is not None:
        task["stage"] = stage
    if progress is not None:
        task["progress"] = progress
    if message is not None:
        task["message"] = message
    if result is not None:
        task["result"] = result
    if error is not None:
        task["error"] = error

    _persist_task_state(task_id, task)
    event = _build_task_event(task_id, task, include_result=True)
    _broadcast_task_event(task_id, event)


@router.post(
    "/plan",
    summary="提交旅行规划任务",
    description="异步提交旅行规划请求，立即返回 task_id；可通过 WebSocket 或 /trip/status/{task_id} 获取执行状态",
)
async def plan_trip(request: TripRequest):
    """提交旅行规划任务（立即返回 task_id）。"""
    task_id = str(uuid.uuid4())[:8]
    _tasks[task_id] = _create_task_state(task_id)
    _tasks[task_id]["request_payload"] = request.model_dump(mode="json")
    _persist_task_state(task_id, _tasks[task_id])

    _city_display = ' → '.join(cs.city for cs in request.cities) if request.cities else request.city
    print(f"\n{'=' * 60}")
    print(f"📥 收到旅行规划请求 (task_id={task_id}):")
    print(f"   城市: {_city_display}")
    print(f"   日期: {request.start_date} - {request.end_date}")
    print(f"   天数: {request.travel_days}")
    print(f"{'=' * 60}\n")

    await _update_task_state(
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
            trip_content = json.dumps(trip_plan.model_dump(mode="json"), ensure_ascii=False)
        else:
            trip_content = str(trip_plan)

        extractor = PreferenceExtractor()
        prefs = await extractor.extract_preferences(user_query, trip_content)
        mm = MemoryManager.get_instance()
        for content, score in prefs:
            await mm.add_memory(user_id, content, source="implicit", init_weight=score)
        print(f"🧠 用户 {user_id[:8]} 偏好记忆已更新，新增/合并 {len(prefs)} 条")
    except Exception as e:
        print(f"⚠️  偏好记忆提取失败: {e}")


async def _run_trip_planning(task_id: str, request: TripRequest):
    """后台执行旅行规划并推送进度。"""
    try:
        await _update_task_state(
            task_id,
            status="processing",
            stage="initializing",
            progress=10,
            message="正在获取多智能体系统实例...",
        )
        agent = get_trip_planner_agent()

        async def progress_callback(stage: str, message: str, progress: int) -> None:
            await _update_task_state(
                task_id,
                status="processing",
                stage=stage,
                progress=progress,
                message=message,
            )

        trip_plan = await agent.plan_trip(request, progress_callback=progress_callback)

        await _update_task_state(task_id, stage="feasibility_check", progress=90,
            message="正在查询国内景点开放时间与交通耗时（仅提示）...")
        trip_plan = await check_plan(trip_plan)
        recalculate_budget(trip_plan)

        # 异步提取用户偏好到记忆库（不阻塞主流程）
        _user_id = (getattr(request, "user_id", "") or "").strip()
        if _user_id and os.getenv("ENABLE_USER_MEMORY", "false").lower() == "true":
            asyncio.create_task(_save_preferences_after_trip(_user_id, request, trip_plan))

        await _update_task_state(
            task_id,
            status="processing",
            stage="graph_building",
            progress=95,
            message="正在构建知识图谱...",
        )
        graph_data = build_knowledge_graph(trip_plan, language=getattr(request, 'language', 'zh') or 'zh')

        trip_result = TripPlanResponse(
            success=True,
            message="旅行计划生成成功",
            plan_id=task_id,
            data=trip_plan,
            graph_data=graph_data,
        )

        print(f"✅ 任务 {task_id} 完成")
        await _update_task_state(
            task_id,
            status="completed",
            stage="completed",
            progress=100,
            message="旅行计划生成成功",
            result=trip_result,
        )

    except Exception as e:
        print(f"❌ 任务 {task_id} 失败: {e}")
        traceback.print_exc()

        # 针对小红书 Cookie 过期异常做出特殊处理返回给前端
        try:
            from ...services.xhs_service import XHSCookieExpiredError

            if isinstance(e, XHSCookieExpiredError):
                error_msg = f"【认证失败】{str(e)}"
            else:
                error_msg = str(e)
        except ImportError:
            error_msg = str(e)

        await _update_task_state(
            task_id,
            status="failed",
            stage="failed",
            progress=100,
            message=error_msg,
            error=error_msg,
        )


def _saved_plan(plan_id: str, expected_revision: int) -> tuple[dict, TripPlanResponse]:
    task = _get_task(plan_id)
    if not task or task.get("status") != "completed" or task.get("is_preview"):
        raise HTTPException(status_code=404, detail="未找到已完成的旅行计划")
    saved = TripPlanResponse.model_validate(_serialize_result(task["result"]))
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
        if not 1 <= len(day.attractions) <= 20:
            raise HTTPException(status_code=422, detail="每天请保留 1 至 20 个景点。")
        if any(not 1 <= a.visit_duration <= 1440 for a in day.attractions):
            raise HTTPException(status_code=422, detail="景点游览时长需要在 1 至 1440 分钟内。")
        try:
            from datetime import date
            date.fromisoformat(day.date)
        except ValueError:
            raise HTTPException(status_code=422, detail="行程日期格式无效")


def _plan_response(plan: TripPlan, plan_id: str, revision: int, language: str = "zh") -> TripPlanResponse:
    return TripPlanResponse(success=True, message="行程已更新", plan_id=plan_id, data=plan,
        revision=revision, graph_data=build_knowledge_graph(plan, language=language))


@router.post("/plans/{plan_id}/check-day", response_model=TripPlanResponse, summary="检查国内单日行程（仅提示）")
async def check_trip_day(plan_id: str, request: TripDayRequest):
    task, saved = _saved_plan(plan_id, request.expected_revision)
    _validate_draft(request.plan, saved.data)
    if request.day_index >= len(request.plan.days):
        raise HTTPException(status_code=422, detail="所选日期不存在")
    plan = await check_plan(request.plan, request.day_index)
    _saved_plan(plan_id, request.expected_revision)
    language = (task.get("request_payload") or {}).get("language", "zh")
    return _plan_response(plan, plan_id, saved.revision, language)


@router.put("/plans/{plan_id}", response_model=TripPlanResponse, summary="保存编辑后的旅行计划")
async def save_trip_plan(plan_id: str, request: TripSaveRequest):
    task, saved = _saved_plan(plan_id, request.expected_revision)
    _validate_draft(request.plan, saved.data)
    plan = request.plan.model_copy(deep=True)
    # 只查询内容有变化的日期；不信任客户端的“已检查”标志。
    async with DomesticMapClient() as maps:
        for index, (day, previous) in enumerate(zip(plan.days, saved.data.days)):
            if day.model_dump() != previous.model_dump():
                plan.days[index] = await check_day(day, day.city or plan.city, maps)
    recalculate_budget(plan)
    _saved_plan(plan_id, request.expected_revision)
    language = (task.get("request_payload") or {}).get("language", "zh")
    result = _plan_response(plan, plan_id, saved.revision + 1, language)
    old_result = task["result"]
    task["result"] = result
    try:
        _persist_task_state(plan_id, task, strict=True)
    except Exception:
        task["result"] = old_result
        raise HTTPException(status_code=500, detail="保存失败，原行程已保留，请稍后重试。")
    _broadcast_task_event(plan_id, _build_task_event(plan_id, task))
    return result


async def _run_day_replanning(task_id: str, plan_id: str, request: TripDayRequest, language: str):
    try:
        from ...services.day_replanner import replan_day
        await _update_task_state(task_id, stage="planning", progress=20, message="正在重规划当天未锁定的景点...")
        plan = await replan_day(request.plan, request.day_index, request.instruction)
        _saved_plan(plan_id, request.expected_revision)
        result = _plan_response(plan, plan_id, request.expected_revision, language)
        await _update_task_state(task_id, status="completed", stage="completed", progress=100,
            message="单日重规划完成，保存后生效", result=result)
    except Exception as error:
        detail = error.detail if isinstance(error, HTTPException) else "单日重规划失败，原行程已保留。请检查服务配置后重试。"
        await _update_task_state(task_id, status="failed", stage="failed", progress=100, message=detail, error=detail)


@router.post("/plans/{plan_id}/replan-day", summary="异步重规划国内单日景点")
async def replan_trip_day(plan_id: str, request: TripDayRequest):
    task, saved = _saved_plan(plan_id, request.expected_revision)
    _validate_draft(request.plan, saved.data)
    if request.day_index >= len(request.plan.days):
        raise HTTPException(status_code=422, detail="所选日期不存在")
    if all(a.locked for a in request.plan.days[request.day_index].attractions):
        raise HTTPException(status_code=422, detail="当天景点已全部锁定，请先解锁需要替换的景点。")
    task_id = uuid.uuid4().hex[:8]
    _tasks[task_id] = {**_create_task_state(task_id), "is_preview": True, "plan_id": plan_id}
    _persist_task_state(task_id, _tasks[task_id])
    language = (task.get("request_payload") or {}).get("language", "zh")
    asyncio.create_task(_run_day_replanning(task_id, plan_id, request, language))
    return {"task_id": task_id, "plan_id": plan_id, "status": "processing", "ws_url": f"/api/trip/ws/{task_id}"}


@router.websocket("/ws/{task_id}")
async def trip_task_ws(websocket: WebSocket, task_id: str):
    """WebSocket 订阅任务状态。"""
    await websocket.accept()
    task = _get_task(task_id)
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

    queue: asyncio.Queue = asyncio.Queue()
    task["subscribers"].append(queue)

    # 先发送快照，保证前端后连也能同步当前状态
    snapshot = _build_task_event(task_id, task, include_result=True)
    await websocket.send_json(snapshot)
    if snapshot["status"] in _FINAL_TASK_STATUS:
        try:
            await websocket.close()
        except Exception:
            pass
        task["subscribers"] = [q for q in task.get("subscribers", []) if q is not queue]
        return

    try:
        while True:
            event = await queue.get()
            await websocket.send_json(event)
            if event.get("status") in _FINAL_TASK_STATUS:
                break
    except WebSocketDisconnect:
        pass
    finally:
        task = _tasks.get(task_id)
        if task:
            task["subscribers"] = [q for q in task.get("subscribers", []) if q is not queue]
        try:
            await websocket.close()
        except Exception:
            pass


@router.get(
    "/history",
    summary="最近历史计划",
    description="返回最近成功生成的旅行计划摘要，供首页快速找回历史计划",
)
async def get_trip_history(limit: int = 10):
    """查询最近的历史计划摘要。"""
    safe_limit = max(1, min(int(limit or 10), 50))
    return {
        "items": _load_history_items(safe_limit),
    }


@router.get(
    "/status/{task_id}",
    summary="查询任务状态",
    description="轮询旅行规划任务的执行状态和结果（兼容旧客户端）",
)
async def get_task_status(task_id: str):
    """查询任务执行状态。"""
    task = _get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")

    if task["status"] == "completed":
        return {
            "task_id": task_id,
            "plan_id": task.get("plan_id", task_id),
            "status": "completed",
            "result": _serialize_result(task.get("result")),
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
    try:
        agent = get_trip_planner_agent()
        return {
            "status": "healthy",
            "service": "trip-planner",
            "agent_name": agent.planner_agent.name,
            "tools_count": len(agent.weather_agent.list_tools()) + len(agent.hotel_agent.list_tools()),
        }
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"服务不可用: {str(e)}")


_load_persisted_tasks()
