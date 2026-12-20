"""保守解析高德开放时间：不认识的季节/节假日规则返回未知。"""
import re
from datetime import date, timedelta
from typing import Optional

Window = tuple[int, int]
_DAY = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_WEEKDAY = r"(?:周|星期)([一二三四五六日天])"
_TIME_RANGE = re.compile(r"(\d{1,2}):(\d{2})\s*[-—–~～至]\s*(\d{1,2}):(\d{2})")


def _times(text: str) -> Optional[list[Window]]:
    if re.fullmatch(r"\s*(?:全天|24小时|24h|00:00\s*[-—–~～至]\s*24:00)\s*", text, re.I):
        return [(0, 1440)]
    matches = list(_TIME_RANGE.finditer(text))
    if not matches:
        return None
    # 不从含有其他条件或未解释的文字中猜测时间。
    remainder = _TIME_RANGE.sub("", text)
    if re.sub(r"[\s,，、;；()（）]", "", remainder):
        return None
    result = []
    for match in matches:
        h1, m1, h2, m2 = map(int, match.groups())
        if h1 > 23 or h2 > 24 or m1 > 59 or m2 > 59 or (h2 == 24 and m2 != 0):
            return None
        start, end = h1 * 60 + m1, h2 * 60 + m2
        if start == end:
            return None
        result.append((start, end if end > start else end + 1440))
    return result


def _days(label: str) -> Optional[set[int]]:
    if label in ("每天", "每日", "周一至周日", "周一到周日"):
        return set(range(7))
    if label == "工作日":
        # 工作日可能受调休影响，不能直接等同于周一到周五。
        return None
    tokens = list(re.finditer(_WEEKDAY, label))
    if not tokens:
        return None
    remainder = re.sub(_WEEKDAY, "", label)
    if re.sub(r"[\s、,，至到\-—~～]", "", remainder):
        return None
    values = [_DAY[token.group(1)] for token in tokens]
    if re.search(r"至|到|[-—~～]", label):
        if len(values) != 2:
            return None
        start, end = values
        return {(start + n) % 7 for n in range((end - start) % 7 + 1)}
    return set(values)


def _weekly_day(text: str, weekday: int) -> Optional[list[Window]]:
    text = text.strip().replace("：", ":")
    # 日期范围、节假日、季节、入场限制不能按普通每周时间处理。
    if re.search(r"节假|法定|除外|调休|春|夏|秋|冬|旺季|淡季|\d+月|\d{4}|入场|入园|售票|预约|最晚|最后", text):
        return None
    text = re.sub(r"^全年\s*", "", text)
    plain = _times(text)
    if plain is not None:
        return plain
    clauses = re.split(r"[;；\n]|(?<=闭馆)[,，]|(?<=休息)[,，]", text)
    matched: list[Window] = []
    found = False
    for clause in clauses:
        clause = clause.strip()
        if not clause:
            continue
        boundary = re.search(r"\d{1,2}:\d{2}|全天|24小时|闭馆|闭园|不开放|休息|歇业|不营业", clause)
        if not boundary:
            return None
        label = clause[:boundary.start()].strip(" :")
        selected_days = _days(label)
        if selected_days is None:
            return None
        body = clause[boundary.start():].strip()
        if re.fullmatch(r"闭馆|闭园|不开放|休息|歇业|不营业", body):
            periods: Optional[list[Window]] = []
        else:
            periods = _times(body)
        if periods is None:
            return None
        if weekday in selected_days:
            if found and bool(matched) != bool(periods):
                # A closure and an opening for the same weekday are contradictory.
                return None
            found = True
            matched.extend(periods)
    return sorted(matched) if found else None


def opening_windows(
    weekly_text: str, today_text: str, visit_date: date, fetched_date: Optional[date]
) -> Optional[list[Window]]:
    """返回相对参观日零点的开放区间；None=未知，[]=明确闭馆。"""
    if today_text and fetched_date == visit_date:
        today = today_text.strip()
        if today in ("闭馆", "闭园", "休息", "不营业", "不开放"):
            return []
        periods = _times(today)
        if periods is not None:
            # 今日字段可能不包含昨日跨夜时段，凌晨情况仍可由周表补充。
            previous = _weekly_day(weekly_text, (visit_date - timedelta(days=1)).weekday())
            overnight = [(0, end - 1440) for _, end in (previous or []) if end > 1440]
            return sorted(periods + overnight)
    current = _weekly_day(weekly_text, visit_date.weekday())
    if current is None:
        return None
    previous = _weekly_day(weekly_text, (visit_date - timedelta(days=1)).weekday())
    return sorted(current + [(0, end - 1440) for _, end in (previous or []) if end > 1440])


def opening_warning(windows: Optional[list[Window]], arrival: int, departure: int) -> tuple[str, str]:
    if windows is None:
        return "hours_unknown", "开放时间待核实，请以景区官方公告及预约页面为准。"
    if not windows:
        return "closed_day", "按查询到的开放时间，当天可能闭馆；请核实或调整日期。"
    active = next(((start, end) for start, end in windows if start <= arrival < end), None)
    if active is None:
        return "outside_hours", "预计到达时间不在已查询的开放时段内，请核实或调整安排。"
    if departure > active[1]:
        return "insufficient_visit_time", "预计游览结束时间超出开放时段，可能无法完成计划游览。"
    return "", ""
