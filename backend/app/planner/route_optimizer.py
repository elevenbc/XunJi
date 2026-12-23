"""Deterministic paths with fixed hotel endpoints and conservative cross-day swaps."""

import re
from functools import cache, lru_cache
from itertools import combinations, groupby, pairwise

from .visit_constraints import bind_preferences, precedence, timed
from ..models.schemas import Attraction, DayPlan, Location, TripPlan
from ..services.geo import haversine_meters, is_domestic


def _valid_slots(day: DayPlan) -> list[int]:
    flagged = {w.attraction_index for w in day.warnings if w.code == "location_outlier"}
    return [i for i, a in enumerate(day.attractions)
            if i not in flagged and is_domestic(a.location.longitude, a.location.latitude)]


def _point(a: Attraction) -> tuple[float, float]:
    return a.location.longitude, a.location.latitude


def _location_point(location: Location | None):
    if location and is_domestic(location.longitude, location.latitude):
        return location.longitude, location.latitude
    return None


def _hotel(day: DayPlan | None) -> Location | None:
    return day.hotel.location if day and day.hotel else None


def _path(day, start, end):
    points = [_point(day.attractions[i]) for i in _valid_slots(day)]
    if origin := _location_point(start):
        points.insert(0, origin)
    if destination := _location_point(end):
        points.append(destination)
    return points


def _distance_meters(day, start, end=None):
    points = _path(day, start, end or _hotel(day))
    return sum(haversine_meters(a, b) for a, b in pairwise(points))


def compute_day_distance_km(day: DayPlan, *, start_anchor: Location | None = None,
                            end_anchor: Location | None = None) -> float:
    return round(_distance_meters(day, start_anchor, end_anchor) / 1000, 3)


def compute_plan_distance_km(plan: TripPlan) -> float:
    return round(sum((compute_day_distance_km(day, start_anchor=_hotel(plan.days[i - 1]) if i else None)
                      for i, day in enumerate(plan.days)), 0.0), 3)


def _distances(points: list[tuple[float, float]]) -> list[list[float]]:
    matrix = [[0.0] * len(points) for _ in points]
    for i, j in combinations(range(len(points)), 2):
        matrix[i][j] = matrix[j][i] = haversine_meters(points[i], points[j])
    return matrix


def _length(route, distances):
    return sum(distances[i][j] for i, j in pairwise(route))


def _exact(route, movable, distances, required=None):
    """Search every feasible permutation, sharing identical suffixes."""
    free = set(movable)

    @cache
    def search(index, previous, remaining):
        if index == len(route):
            return 0.0, ()
        options = remaining if index in free else (route[index],)
        best = None
        for i, stop in enumerate(options):
            if required and any(k in remaining or (k not in free and k >= index)
                                for k in required.get(stop, ())):
                continue
            rest = remaining[:i] + remaining[i + 1:] if index in free else remaining
            cost, tail = search(index + 1, stop, rest)
            if tail is None:
                continue
            if previous is not None:
                cost += distances[previous][stop]
            if best is None or cost < best[0]:
                best = cost, (stop,) + tail
        return best or (float('inf'), None)

    return search(0, None, tuple(movable))[1]


def _heuristic(route, movable, distances):
    """Nearest neighbor followed by best-improvement reversals of free slots."""
    best = list(route)
    remaining = [route[i] for i in movable]
    for i in movable:
        stop = min(remaining, key=distances[best[i - 1]].__getitem__) if i else remaining[0]
        best[i] = stop
        remaining.remove(stop)
    if _length(route, distances) < _length(best, distances):
        best = list(route)
    cost = _length(best, distances)
    for _ in range(50):
        current = best
        for start, end in combinations(range(len(movable)), 2):
            candidate = current.copy()
            segment = movable[start:end + 1]
            for i, j in zip(segment, reversed(segment)):
                candidate[i] = current[j]
            length = _length(candidate, distances)
            if length < cost - 1e-8:
                best, cost = candidate, length
        if current is best:
            break
    return best


def optimize_day_order(day: DayPlan, *, min_saving_km: float = 0.3,
                       start_anchor: Location | None = None, end_anchor: Location | None = None) -> tuple[DayPlan, bool]:
    result = day.model_copy(deep=True)
    slots = _valid_slots(result)
    stops = [result.attractions[i] for i in slots]
    # Fixed endpoints occupy non-movable slots, just like locked attractions.
    offset = int(_location_point(start_anchor) is not None)
    movable = [i + offset for i, stop in enumerate(stops) if not stop.locked]
    if len(movable) < 2:
        return result, False

    distances = _distances(_path(result, start_anchor, end_anchor or _hotel(result)))
    route = list(range(len(distances)))
    search = _exact if len(movable) <= 8 else _heuristic
    required = precedence(result, slots, offset)

    def valid(order):
        index = {s: i for i, s in enumerate(order)}
        return all(index[a] < index[b] for b, deps in required.items() for a in deps)

    if search is _exact:
        best = search(route, movable, distances, required)
    else:
        best = search(route, movable, distances)
        if required and not valid(best):
            # Stable topological order of the free slots. Locked stops keep their index.
            pending = [best[i] for i in movable]
            best = route.copy()
            for i in movable:
                choice = next((s for s in pending if not required.get(s, set()).intersection(pending)), None)
                if choice is None:
                    return result, False
                best[i] = choice
                pending.remove(choice)
    if not best or not valid(best):
        return result, False
    saved_m = round(_length(route, distances)) - round(_length(best, distances))
    mandatory = any(s.follows or timed(s.visit_window)
                    or s.opening_hours.status == "available" for s in stops)
    if (valid(route) or not mandatory) and (saved_m <= 0 or saved_m / 1000 < min_saving_km):
        return result, False
    for i in movable:
        result.attractions[slots[i - offset]] = stops[best[i] - offset]
    result.schedule_stale = True
    result.wait_before.clear()
    result.timeline = None
    return result, True


def _insert(route, stop, distances):
    """Cheapest insertion into a dense day's existing heuristic path."""
    edges = distances[stop]
    extra, position = min((edges[route[0]], 0), (edges[route[-1]], len(route)))
    for i, (a, b) in enumerate(pairwise(route), 1):
        delta = edges[a] + edges[b] - distances[a][b]
        if delta < extra:
            extra, position = delta, i
    return _length(route, distances) + extra, route[:position] + (stop,) + route[position:]


def _cluster(days: list[DayPlan]) -> int:
    """Propose cross-day swaps using open paths. The caller verifies anchored costs."""
    slots = [_valid_slots(day) for day in days]
    stops = []
    routes = []
    for day, indices in zip(days, slots):
        routes.append(tuple(range(len(stops), len(stops) + len(indices))))
        stops.extend(day.attractions[i] for i in indices)
    active = [i for i, route in enumerate(routes) if route]
    if len(active) < 2:
        return 0
    distances = _distances(list(map(_point, stops)))

    # Share identical permutation suffixes across trial swaps (open-path DP).
    @lru_cache(maxsize=32768)
    def suffix(last, rest):
        if not rest:
            return 0.0
        if len(rest) == 1:
            return distances[last][rest[0]]
        if len(rest) == 2:
            a, b = rest
            return distances[a][b] + min(distances[last][a], distances[last][b])
        return min(distances[last][stop] + suffix(stop, rest[:i] + rest[i + 1:])
                   for i, stop in enumerate(rest))

    @lru_cache(maxsize=512)
    def partitions(rest):
        # A path through the incoming stop splits into two paths starting
        # there. Fix one point on the left to skip mirror-image partitions.
        return [((rest[0],) + left, tuple(x for x in rest[1:] if x not in left))
                for size in range(len(rest)) for left in combinations(rest[1:], size)]

    def replace(route, i, incoming):
        rest = route[:i] + route[i + 1:]
        if len(route) > 8:
            return _insert(rest, incoming, distances)
        trial = route[:i] + (incoming,) + route[i + 1:]
        if not rest:
            return 0.0, trial
        cost = min(suffix(incoming, a) + suffix(incoming, b) for a, b in partitions(rest))
        return cost, trial

    @cache
    def prepare(route):
        if len(route) > 8:
            route = tuple(_heuristic(route, range(len(route)), distances))
            return _length(route, distances), route
        cost = min(suffix(stop, route[:i] + route[i + 1:]) for i, stop in enumerate(route))
        return cost, route

    @cache
    def best_swap(left, right):
        first, left = prepare(left)
        second, right = prepare(right)
        best = 0.0, None, None
        for a, x in enumerate(left):
            for b, y in enumerate(right):
                one, new_left = replace(left, a, y)
                two, new_right = replace(right, b, x)
                gain = first + second - one - two
                if gain > best[0] + 1e-8:
                    best = gain, new_left, new_right
        return best

    swaps = 0
    for _ in range(50):
        best = None
        gain = 0.0
        for i, j in combinations(active, 2):
            saving, left, right = best_swap(routes[i], routes[j])
            if saving > gain:
                gain, best = saving, (i, j, left, right)
        if best is None:
            break
        i, j, routes_left, routes_right = best
        routes[i], routes[j] = routes_left, routes_right
        swaps += 1

    for day, indices, route in zip(days, slots, routes):
        for index, stop in zip(indices, route):
            if day.attractions[index] is not stops[stop]:
                day.attractions[index] = stops[stop]
                day.schedule_stale = True
                day.wait_before = {}
                day.timeline = None
    return swaps


def _allow_cluster(plan: TripPlan, days: list[DayPlan]) -> bool:
    brief = plan.planning_brief or {}
    if (plan.route_mode == "regional_loop" or brief.get("route_mode") == "regional_loop"
            or plan.scope in ("province", "region")):
        return False
    if re.search(r"自驾|环线|环游|驾车|driving", " ".join([
        plan.focus_notes, str(brief.get("travel_mode", "")),
        *(f"{day.transportation} {day.transfer_info or ''} {day.description}" for day in days),
    ]), re.I):
        return False
    if any(len({getattr(day, key) for day in days}) > 1 for key in ("zone", "overnight_zone")):
        return False
    centers = []
    for day in days:
        points = [_point(day.attractions[i]) for i in _valid_slots(day)]
        if not points or day.start_anchor or day.end_anchor:
            return False
        centers.append(tuple(sum(axis) / len(points) for axis in zip(*points)))
    return all(haversine_meters(a, b) <= 40000 for a, b in combinations(centers, 2))


def optimize_plan_routes(plan: TripPlan, *, min_saving_km: float = 0.3) -> tuple[TripPlan, dict]:
    # optimize_day_order deep-copies each day, so only copy the other fields here.
    result = plan.model_copy(update={"days": []}).model_copy(deep=True)
    plan = plan.model_copy(deep=True)
    bind_preferences(plan)
    before = compute_plan_distance_km(plan)

    def eligible_city(day):
        if day.day_type != "sightseeing" or day.is_transfer_day or any(
                a.locked or a.visit_window or a.follows for a in day.attractions):
            return None
        if not day.city and len(plan.cities) > 1:
            return None
        return day.city or plan.city

    def order_days(days):
        return [optimize_day_order(day, min_saving_km=min_saving_km,
                                   start_anchor=_hotel(plan.days[i - 1]) if i else None)
                for i, day in enumerate(days, start=len(result.days))]

    swaps = reordered = 0
    for city, group in groupby(plan.days, key=eligible_city):
        originals = list(group)
        days = originals
        count = 0
        if city and len(days) >= 2 and _allow_cluster(plan, days):
            # Clustering only changes list membership and the day stale flag.
            days = [d.model_copy(update={"attractions": d.attractions.copy()}) for d in originals]
            count = _cluster(days)
        ordered = order_days(days)
        # The cluster search scores open paths. Reject a swap if the actual
        # hotel-to-hotel cost would grow on even one day.
        if count:
            baseline = order_days(originals)
            gains = []
            for i, ((old, _), (new, _)) in enumerate(zip(baseline, ordered), start=len(result.days)):
                anchor = _hotel(plan.days[i - 1]) if i else None
                gains.append(_distance_meters(old, anchor) - _distance_meters(new, anchor))
            if min(gains) < 0 or sum(gains) < max(1, min_saving_km * 1000):
                ordered, count = baseline, 0
        swaps += count
        reordered += sum(changed for _, changed in ordered)
        result.days.extend(day for day, _ in ordered)
    after = compute_plan_distance_km(result)
    saved = round(before - after, 3)
    return result, {
        "before_km": before, "after_km": after, "saved_km": saved,
        "reduction_pct": round(100 * saved / before, 2) if before else 0.0,
        "days_reordered": reordered, "cross_day_swaps": swaps,
    }
