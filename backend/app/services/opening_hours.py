"""保守解析高德开放时间：不认识的季节/节假日规则返回未知。"""
import re
from calendar import monthrange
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
    parts = re.split(r"[、,，]", label)
    if len(parts) > 1:
        groups = [_days(part.strip()) for part in parts]
        return set().union(*groups) if all(groups) else None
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


_SEASON = re.compile(r"(\d{1,2})月(?:(\d{1,2})日)?(?:至|到|-)(?:次年)?(\d{1,2})月(?:(\d{1,2})日)?")
_CUTOFF = re.compile(r"(?:最晚(?:进入|入园|入场)?\s*(\d{1,2}:\d{2})(?:进入|入园|入场)?|"
                     r"(\d{1,2}:\d{2})\s*停止(?:入场|入园|检票))")
_NOTICE = re.compile(r"[,，;；]\s*具体(?:营业状态|开放时间)以(?:当天开放情况|现场公示|官方通知)为准[。.]?\s*$")


def _season(text, visit):
    """Select exactly one date range. Never apply a summer clause to a winter date."""
    parts = re.split("[;；]", text)
    selected = []
    for part in parts:
        part = part.strip().removeprefix("全年").strip()
        closed = re.fullmatch(r"((?:周|星期)[一二三四五六日天])\s*(?:全天)?(?:关闭|闭馆|闭园|休息|不开放)", part)
        if closed:
            if visit.weekday() in _days(closed[1]):
                selected.append(closed[1] + "闭馆")
            continue
        matches = list(_SEASON.finditer(part))
        if not matches:
            return None
        offset = 0
        active = False
        for match in matches:
            # A standalone month in a comma list means that entire month.
            prefix = part[offset:match.start()].strip(" ,，、与")
            if prefix:
                return None
            a, b, c, d = match.groups()
            try:
                first = date(visit.year, int(a), int(b or 1))
                last = date(visit.year, int(c), int(d or monthrange(visit.year, int(c))[1]))
            except ValueError:
                return None
            active |= first <= visit <= last if first <= last else visit >= first or visit <= last
            offset = match.end()
        if active:
            tail = part[offset:].strip()
            weekdays = re.match(r"^((?:周|星期)[一二三四五六日天至到、,，周星期\-—~～]+)\s*", tail)
            if weekdays:
                group = _days(weekdays[1])
                if not group:
                    return None
                if visit.weekday() not in group:
                    continue
            selected.append(tail)
    return selected[0] if len(selected) == 1 else None


def _dated(text, visit):
    text = _NOTICE.sub("", text.strip().replace("：", ":"))
    text = re.sub(r"[,，]\s*门票\d+(?:\.\d+)?元/人$", "", text)
    # Apply lighting/shop annotations only to the explicitly all-day public area.
    text = re.sub(r"^00:00-24:00[；;]亮灯时间\d{1,2}:\d\d[,，]商户\d{1,2}:\d\d-\d{1,2}:\d\d(?:\(酒吧除外\))?$",
                  "00:00-24:00", text)
    text = re.sub(r"(?<=[,，、])(\d{1,2})月(?=\s+周)", r"\1月至\1月", text)
    # An exception limited to one weekday is irrelevant on a different weekday.
    def other_weekday(match):
        return match[0] if visit.weekday() in _days(match[2]) else ""
    text = re.sub(r"([;；])((?:周|星期)[一二三四五六日天])闭馆[（(]节假日除外[）)](?=[;；]|$)",
                  other_weekday, text)
    if re.search(r"法定|节假|调休|春节|国庆|清明|除外|临时|暂停|园中园", text):
        return None, None
    # One dated override over an explicit year-round baseline.
    override = re.fullmatch(r"全年([^,，;；]+)[,，](?:暑期|寒假|暑假)?(" + _SEASON.pattern + r")[: ]+(.+)", text)
    if override and _times(override[1]) and _times(override[7]):
        text = _season(override[2] + " " + override[7], visit)
        if not text:
            # Invalid dates must never fall back to the normal opening hours.
            try:
                for m, d in [(override[3], override[4]), (override[5], override[6])]:
                    date(visit.year, int(m), int(d or 1))
            except ValueError:
                return None, None
            text = override[1]
    if "月" in text:
        text = _season(text, visit)
        if not text:
            return None, None
    cutoff = None
    match = _CUTOFF.search(text)
    if match:
        # Never apply one clause's entry restriction to a different weekday or time slot.
        if len(_TIME_RANGE.findall(text)) != 1 or re.search("[;；]", text):
            return None, None
        h, m = map(int, (match[1] or match[2]).split(":"))
        if h > 23 or m > 59:
            return None, None
        cutoff = h * 60 + m
        text = (text[:match.start()] + text[match.end():]).strip(" ,，()（）")
    text = re.sub(r"(?<=\d)开放$", "", text).strip()
    text = re.sub(r"^24小时营业$", "24小时", text)
    result = _weekly_day(text, visit.weekday())
    if cutoff is not None and not any(a <= cutoff <= b for a, b in result or []):
        return None, None
    return result, cutoff


def visit_schedule(weekly, today, visit, fetched):
    """Return opening periods and the latest permitted entry separately."""
    periods, cutoff = _dated(weekly, visit)
    if today and fetched == visit:
        if today.strip() in {"闭馆", "闭园", "休息", "不营业", "不开放"}:
            return [], None
        current, today_cutoff = _dated(today, visit)
        if current is not None:
            periods = current
            if today_cutoff is not None:
                cutoff = today_cutoff
        elif re.search("停止|最晚|限定|暂停|闭馆", today):
            return None, None
    if periods is None:
        return None, None
    previous, _ = _dated(weekly, visit - timedelta(days=1))
    return sorted(periods + [(0, b - 1440) for _, b in (previous or []) if b > 1440]), cutoff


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
