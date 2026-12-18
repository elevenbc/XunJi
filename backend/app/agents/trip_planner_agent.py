"""保留原有规划器导入路径和运行时重置接口。"""

from ..planner.pipeline import DomesticTripPlanner

MultiAgentTripPlanner = DomesticTripPlanner
_planner: DomesticTripPlanner | None = None


def get_trip_planner_agent() -> DomesticTripPlanner:
    global _planner
    if _planner is None:
        _planner = DomesticTripPlanner()
    return _planner


def reset_trip_planner_agent() -> None:
    global _planner
    _planner = None
