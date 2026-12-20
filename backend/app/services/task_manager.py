"""Trip task lifecycle, durable updates and in-process progress subscriptions."""

import asyncio
from hashlib import sha256
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path

from loguru import logger

from ..storage.trip_repository import RevisionConflict, TripRepository


_RESTART_REASON = "服务已重启，未完成的旅行规划任务无法恢复，请重新生成。"


def _serialize(value):
    return value.model_dump(mode="json") if hasattr(value, "model_dump") else value


class TripTaskManager:
    def __init__(self, repository: TripRepository | None = None):
        self._repository = repository
        self._tasks: dict[str, dict] = {}
        self._subscribers: dict[str, set[asyncio.Queue]] = {}

    @staticmethod
    def _digest(record):
        return sha256(record.model_dump_json().encode("utf-8")).hexdigest()

    def remember_repair(self, plan_id, revision, record):
        self.repository.remember_repair(plan_id, revision, self._digest(record))

    def verified_records(self, plan_id, saved, draft):
        records = list(saved.data.decisions)
        seen = {item.id for item in records}
        pending = [item for item in draft.decisions if item.id not in seen]
        if pending:
            proofs = self.repository.repair_proofs(plan_id, saved.revision)
            for item in pending:
                if item.id not in seen and self._digest(item) in proofs:
                    records.append(item.model_copy(deep=True))
                    seen.add(item.id)
        return records

    @property
    def repository(self) -> TripRepository:
        # Importing the router should not open or recover a production database.
        if self._repository is None:
            self._repository = TripRepository()
        return self._repository

    def bootstrap(self, legacy_dir: Path | None = None) -> None:
        repo = self.repository
        if legacy_dir is None:
            legacy_dir = repo.legacy_dir
        imported = repo.migrate_legacy_json_dir(legacy_dir) if legacy_dir.is_dir() else 0
        recovered = repo.mark_unfinished_tasks_failed(_RESTART_REASON)
        self._tasks = {task["task_id"]: task for task in repo.list_all_tasks()}
        logger.info("已加载 {} 个旅行任务，导入 {} 个，重启后标记失败 {} 个",
                    len(self._tasks), imported, recovered)

    def create_task(self, task_id: str, *, plan_id: str | None = None,
                    request_payload: dict | None = None, is_preview: bool = False) -> dict:
        now = datetime.now().isoformat(timespec="microseconds")
        task = {
            "task_id": task_id,
            "plan_id": plan_id or task_id,
            "status": "processing",
            "stage": "submitted",
            "progress": 0,
            "message": "任务已提交，等待执行...",
            "result": None,
            "error": None,
            "request_payload": _serialize(request_payload),
            "is_preview": is_preview,
            "created_at": now,
            "updated_at": now,
        }
        self._persist(task)
        self._tasks[task_id] = task
        return task

    def get_task(self, task_id: str) -> dict | None:
        if task_id not in self._tasks or self._tasks[task_id]["status"] == "waiting":
            task = self.repository.get_task(task_id)
            if task is None:
                return None
            self._tasks[task_id] = task
        return self._tasks[task_id]

    def get_plan_task(self, plan_id: str) -> dict | None:
        # Generated plans normally share their task ID. Imported plans can have a separate ID.
        task = self._tasks.get(plan_id)
        if task and task["plan_id"] == plan_id and task["status"] == "completed" and not task["is_preview"]:
            return task
        task = self.repository.get_plan_task(plan_id)
        if task is not None:
            self._tasks[task["task_id"]] = task
        return task

    def _persist(self, task: dict, *, strict: bool = False, revision_summary: str | None = None,
                 expected_revision: int | None = None, expected_status: str | None = None) -> None:
        try:
            self.repository.upsert_task(task, revision_summary=revision_summary,
                                        expected_revision=expected_revision, expected_status=expected_status)
        except RevisionConflict:
            self._tasks.pop(task["task_id"], None)
            raise
        except Exception as exc:
            logger.error("持久化旅行任务 {} 失败: {}", task["task_id"], exc)
            if strict:
                raise

    def _publish(self, task: dict) -> None:
        task_id = task["task_id"]
        self._tasks[task_id] = task
        event = self.build_event(task_id, task)
        for queue in self._subscribers.get(task_id, ()):
            queue.put_nowait(event)

    def update_task(self, task_id: str, *, status=None, stage=None, progress=None,
                    message=None, result=None, error=None, strict=False, change_summary="",
                    expected_status=None) -> dict | None:
        previous = self.get_task(task_id)
        if expected_status is not None and (not previous or previous["status"] != expected_status):
            raise RevisionConflict()
        if previous is None:
            return None
        task = previous.copy()
        changes = {"status": status, "stage": stage, "progress": progress, "message": message,
                   "result": _serialize(result), "error": error}
        task.update({key: value for key, value in changes.items() if value is not None})
        task["updated_at"] = datetime.now().isoformat(timespec="microseconds")
        completed = (
            previous["status"] != "completed" and task["status"] == "completed"
            and not task["is_preview"] and (task["result"] or {}).get("data") is not None
        )
        self._persist(task, strict=strict, revision_summary=change_summary if completed else None,
                      expected_status=expected_status)
        self._publish(task)
        return task

    def save_plan_revision(self, plan_id: str, new_result, *, change_summary="手动编辑保存") -> None:
        current = self.get_plan_task(plan_id)
        if current is None:
            raise ValueError("未找到已完成的旅行计划")
        revision = current["result"].get("revision", 1)
        result = {"revision": revision + 1, **_serialize(new_result)}
        if result["revision"] != revision + 1:
            raise RevisionConflict()
        # Publish only after both writes commit. Failed edits never reach readers or queues.
        task = {**current, "result": result, "updated_at": datetime.now().isoformat(timespec="microseconds")}
        self._persist(task, strict=True, revision_summary=change_summary, expected_revision=revision)
        self._publish(task)

    def subscribe(self, task_id: str) -> asyncio.Queue:
        queue = asyncio.Queue()
        self._subscribers.setdefault(task_id, set()).add(queue)
        return queue

    def unsubscribe(self, task_id: str, queue: asyncio.Queue) -> None:
        queues = self._subscribers.get(task_id)
        if queues:
            queues.discard(queue)
            if not queues:
                del self._subscribers[task_id]

    @staticmethod
    def build_event(task_id: str, task: dict, include_result: bool = True) -> dict:
        event = {
            "task_id": task_id,
            "plan_id": task.get("plan_id", task_id),
            "status": task["status"],
            "stage": task["stage"],
            "progress": task["progress"],
            "message": task["message"],
        }
        if task.get("error"):
            event["error"] = task["error"]
        if task["status"] == "failed" and task.get("request_payload") is not None:
            event["request_payload"] = task["request_payload"]
        if include_result and task.get("result") is not None:
            event["choice" if task["status"] == "waiting" else "result"] = _serialize(task["result"])
        return event

    async def events(self, task_id: str) -> AsyncIterator[dict]:
        """Subscribe and take the initial snapshot without an intervening await."""
        queue = self.subscribe(task_id)
        try:
            event = self.build_event(task_id, self.get_task(task_id))
            while True:
                yield event
                if event["status"] in ("completed", "failed", "waiting"):
                    return
                event = await queue.get()
        finally:
            self.unsubscribe(task_id, queue)

    def list_history(self, limit: int = 10) -> list[dict]:
        return self.repository.list_history_items(limit)

    def list_revisions(self, plan_id: str) -> list[dict]:
        return self.repository.list_revisions(plan_id)

    def get_revision(self, plan_id: str, revision: int) -> dict | None:
        return self.repository.get_revision(plan_id, revision)
