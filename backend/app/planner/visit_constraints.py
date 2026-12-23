"""Only bind a time or dependency when its target is identifiable."""
import re

from ..models.schemas import VisitWindow
from ..services.decisions import ensure_visits
from ..services.timeline import windows_for

# Local arrival preferences, never a claim about actual sunrise or sunset.
PERIODS = {"凌晨": (0, 359), "日出": (240, 479), "清晨": (300, 539),
           "早上": (360, 659), "上午": (360, 719), "中午": (660, 839),
           "下午": (720, 1079), "傍晚": (990, 1199), "日落": (960, 1199),
           "黄昏": (990, 1199), "晚上": (1080, 1439), "夜游": (1080, 1439),
           "夜景": (1080, 1439), "夜间": (1080, 1439)}
TIME = re.compile(r"(?<!\d)(?:[01]?\d|2[0-3])[:：][0-5]\d|" + "|".join(PERIODS))
NEGATED = re.compile("避开|不去|不要|不想|避免|不安排|无需|不参加")
_VISIT = re.compile(r"\s*(?:左右|前后|上下)?\s*(?:抵达|到达|游览|前往|入园|进入|到(?!\s*[\d期点时]))")
_BACKGROUND = re.compile(r"高峰|亮灯|熄灯|开放|营业|开馆|闭馆|开园|闭园|停止|截止|最晚|禁止|勿|不建议|不宜|别在|不推荐")
_RANGE = re.compile(r"\d{1,2}[:：]\d{2}\s*(?:至|到|[-~～—–])\s*\d{1,2}[:：]\d{2}")
TOPICS = re.compile("步行街|夜市|竹筏|散步|徒步|喝茶|古寨|小吃|海洋生物|日出|日落|夜景|博物馆|水族馆|美术馆|古镇")


def resolve(text, stops):
    topics = set(TOPICS.findall(text))
    scores = []
    for stop in stops:
        name = stop.name_zh or stop.name
        exact = max((len(n) for n in (name, stop.name, name.split("-")[0]) if len(n) >= 2 and n in text),
                    default=0)
        subject = re.sub(r"想去|参观|希望|游览|去|到|先|想看|看看|打算|预约|[的了]", "", TIME.sub("", text))
        shared = (len(subject) >= 2 and subject in name) or any(
            text[i:i+3] in name for i in range(len(text)-2))
        score = exact * 10 + 5 * shared + sum(3 if t in name else 1 if t in stop.description else 0
                                               for t in topics)
        if score:
            scores.append((score, stop))
    best = max((score for score, _ in scores), default=0)
    matches = [s for score, s in scores if score == best]
    return matches[0] if len(matches) == 1 else None


def _description_window(stop):
    clauses = re.split(r"[。！？；，,;\n]", stop.description.strip())
    for clause in clauses:
        if _RANGE.search(clause):
            continue
        for match in TIME.finditer(clause):
            action = _VISIT.match(clause, match.end())
            if (not action or NEGATED.search(clause[:match.start()]) or _BACKGROUND.search(clause[:match.start()])
                    or re.match(r"\s*(?:截止|高峰|限制|结束|停止)", clause[action.end():])):
                continue
            label = match[0]
            if label in PERIODS:
                start, end = PERIODS[label]
            else:
                hour, minute = map(int, label.replace("：", ":").split(":"))
                if hour < 12 and re.search("下午|晚上|傍晚", clause[:match.start()]):
                    hour += 12
                at = hour * 60 + minute
                start, end = max(0, at - 30), min(1439, at + 30)
            return VisitWindow(label=label, earliest=start, latest=end, explicit=False)

    first = clauses[0]
    match = TIME.match(first)
    if (match and match[0] in PERIODS and not NEGATED.search(first)
            and not _BACKGROUND.search(first) and not _RANGE.search(first)):
        label = match[0]
    elif "夜市" in stop.name:
        label = "晚上"
    else:
        return None
    start, end = PERIODS[label]
    return VisitWindow(label=label, earliest=start, latest=end, explicit=False)


def bind_preferences(plan):
    stops = [s for day in plan.days for s in day.attractions]
    notes = re.sub(r"[，,]\s*(?=再|然后|接着)", "", plan.focus_notes or "")
    for clause in re.split(r"[。！？；，,;\n]", notes):
        if not clause or NEGATED.search(clause):
            continue
        for part in re.split(r"(?:然后|接着|再去)", clause):
            times = TIME.findall(part)
            if not times:
                continue
            stop = resolve(part, stops)
            if not stop:
                continue
            label = times[-1]
            interval = re.search(r"(\d{1,2})[:：]([0-5]\d)\s*(?:至|到|[-~—])\s*(\d{1,2})[:：]([0-5]\d)", part)
            if interval:
                h, m, end_h, end_m = map(int, interval.groups())
                start, end = h * 60 + m, end_h * 60 + end_m
                if start <= end < 1440:
                    stop.visit_window = VisitWindow(label=interval[0], earliest=start, latest=end)
                continue
            if label in PERIODS:
                start, end = PERIODS[label]
            else:
                h, m = map(int, label.replace("：", ":").split(":"))
                if h < 12 and re.search("下午|晚上|傍晚", part):
                    h += 12
                start = end = h * 60 + m
            stop.visit_window = VisitWindow(label=label, earliest=start, latest=end)
        order = re.search(r"先(.+?)(?:然后|再|接着)(.+)", clause)
        if order:
            ensure_visits(plan, initial=True)
            first, second = (resolve(v, stops) for v in order.groups())
            if first and second and first is not second and first.visit_id not in second.follows:
                second.follows.append(first.visit_id)
    for stop in stops:
        if stop.visit_window:
            continue
        # Protect commitments in the draft, but never interpret arbitrary travel tips as requests.
        stop.visit_window = _description_window(stop)


def timed(window):
    return window is not None and (window.explicit or bool(re.fullmatch(r"\d{1,2}[:：]\d{2}", window.label)))


def precedence(day, slots, offset):
    """Translate visit IDs and broad time bands into partial order, leaving ties movable."""
    stops = {i + offset: day.attractions[slot] for i, slot in enumerate(slots)}
    required = {i: set() for i in stops}
    start = int(day.start_time[:2]) * 60 + int(day.start_time[3:])

    # On re-optimization only use previously verified windows for this actual date.
    hours = {i + offset: windows_for(day, slot) for i, slot in enumerate(slots)
             if day.attractions[slot].opening_hours.status == "available"}

    def band(stop):
        window = stop.visit_window
        if not window or (not window.explicit and window.earliest < 960):
            return 1
        if window.latest < 720:
            return 0
        if window.earliest >= max(960, start + 120):
            return 2
        return 1

    for i, a in stops.items():
        for j, b in stops.items():
            if i == j:
                continue
            if a.visit_id in b.follows:
                required[j].add(i)
            elif b.visit_id not in a.follows:
                if hours.get(i) and hours.get(j) and (hours[i][-1][1] <= hours[j][0][0]
                                                       or hours[j][-1][1] <= hours[i][0][0]):
                    earlier = hours[i][-1][1] <= hours[j][0][0]
                elif timed(a.visit_window) and timed(b.visit_window):
                    earlier = a.visit_window.latest < b.visit_window.earliest
                else:
                    earlier = band(a) < band(b)
                if earlier:
                    required[j].add(i)
    return {i: r for i, r in required.items() if r}
