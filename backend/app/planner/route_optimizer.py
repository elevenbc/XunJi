"""Deterministic open paths. Hotels, meals and inter-city legs are not scored."""

from functools import cache, lru_cache
from itertools import combinations, groupby, pairwise

from ..models.schemas import Attraction, DayPlan, TripPlan
from ..services.geo import haversine_meters, is_domestic


def _valid_slots(day: DayPlan) -> list[int]:
    return [i for i, a in enumerate(day.attractions)
            if is_domestic(a.location.longitude, a.location.latitude)]


def _point(a: Attraction) -> tuple[float, float]:
    return a.location.longitude, a.location.latitude


def compute_day_distance_km(day: DayPlan) -> float:
    points = (_point(day.attractions[i]) for i in _valid_slots(day))
    return round(sum(haversine_meters(a, b) for a, b in pairwise(points)) / 1000, 3)


def compute_plan_distance_km(plan: TripPlan) -> float:
    return round(sum((compute_day_distance_km(day) for day in plan.days), 0.0), 3)


def _distances(stops: list[Attraction]) -> list[list[float]]:
    points = list(map(_point, stops))
    matrix = [[0.0] * len(points) for _ in points]
    for i, j in combinations(range(len(points)), 2):
        matrix[i][j] = matrix[j][i] = haversine_meters(points[i], points[j])
    return matrix


def _length(route, distances):
    return sum(distances[i][j] for i, j in pairwise(route))


def _exact(route, movable, distances):
    """Search every feasible permutation, sharing identical suffixes."""
    free = set(movable)

    @cache
    def search(index, previous, remaining):
        if index == len(route):
            return 0.0, ()
        options = remaining if index in free else (route[index],)
        best = None
        for i, stop in enumerate(options):
            rest = remaining[:i] + remaining[i + 1:] if index in free else remaining
            cost, tail = search(index + 1, stop, rest)
            if previous is not None:
                cost += distances[previous][stop]
            if best is None or cost < best[0]:
                best = cost, (stop,) + tail
        return best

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


def optimize_day_order(day: DayPlan, *, min_saving_km: float = 0.3) -> tuple[DayPlan, bool]:
    result = day.model_copy(deep=True)
    slots = _valid_slots(result)
    stops = [result.attractions[i] for i in slots]
    movable = [i for i, stop in enumerate(stops) if not stop.locked]
    if len(movable) < 2:
        return result, False

    distances = _distances(stops)
    route = list(range(len(stops)))
    search = _exact if len(movable) <= 8 else _heuristic
    best = search(route, movable, distances)
    saved_m = round(_length(route, distances)) - round(_length(best, distances))
    if saved_m <= 0 or saved_m / 1000 < min_saving_km:
        return result, False
    for i in movable:
        result.attractions[slots[i]] = stops[best[i]]
    result.schedule_stale = True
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


def _cluster(days: list[DayPlan]) -> tuple[int, int]:
    """Return swaps and the cost in meters of optimizing each original day alone."""
    slots = [_valid_slots(day) for day in days]
    stops = []
    routes = []
    for day, indices in zip(days, slots):
        routes.append(tuple(range(len(stops), len(stops) + len(indices))))
        stops.extend(day.attractions[i] for i in indices)
    active = [i for i, route in enumerate(routes) if route]
    if len(active) < 2:
        return 0, 0
    distances = _distances(stops)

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
    baseline_m = sum(round(prepare(routes[i])[0]) for i in active)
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
    return swaps, baseline_m


def optimize_plan_routes(plan: TripPlan, *, min_saving_km: float = 0.3) -> tuple[TripPlan, dict]:
    # optimize_day_order deep-copies each day, so only copy the other fields here.
    result = plan.model_copy(update={"days": []}).model_copy(deep=True)
    before = compute_plan_distance_km(plan)

    def eligible_city(day):
        if day.is_transfer_day or any(a.locked for a in day.attractions):
            return None
        if not day.city and len(plan.cities) > 1:
            return None
        return day.city or plan.city

    def order_days(days):
        return [optimize_day_order(day, min_saving_km=min_saving_km) for day in days]

    swaps = reordered = 0
    for city, group in groupby(plan.days, key=eligible_city):
        originals = list(group)
        days = originals
        count = baseline_m = 0
        if city and len(days) >= 2:
            # Clustering only changes list membership and the day stale flag.
            days = [d.model_copy(update={"attractions": d.attractions.copy()}) for d in originals]
            count, baseline_m = _cluster(days)
        ordered = order_days(days)
        # The daily threshold can suppress a reversal assumed by the swap
        # objective. Only keep swaps that beat the original optimized paths.
        if count and sum(round(compute_day_distance_km(d) * 1000) for d, _ in ordered) >= baseline_m:
            ordered, count = order_days(originals), 0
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
