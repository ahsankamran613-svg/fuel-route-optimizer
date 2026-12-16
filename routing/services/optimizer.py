import math
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache

from django.conf import settings

from routing.models import FuelStation

EARTH_RADIUS_MILES = 3958.7613
GRID_CELL_DEGREES = 0.25  # ~17 miles N-S; keeps spatial lookups fast with zero extra packages.
ROUTE_SAMPLE_STEP_MILES = 5.0
DEFAULT_CORRIDOR_MILES = 15.0
WIDE_CORRIDOR_MILES = 35.0
START_SEARCH_MILES = 25.0
MIN_PRACTICAL_LEG_MILES = 200.0  # Avoid tiny 1-2 gallon micro-stops along the highway.


class FuelOptimizationError(Exception):
    """Raised when no valid sequence of fuel stops can cover the route within vehicle range."""


@dataclass(frozen=True)
class StationCandidate:
    opis_id: int
    name: str
    address: str
    city: str
    state: str
    retail_price: float
    latitude: float
    longitude: float
    mile_marker: float
    distance_from_route: float


@dataclass(frozen=True)
class FuelStop:
    station: StationCandidate
    gallons: float
    cost_usd: float


@dataclass(frozen=True)
class FuelPlan:
    stops: list[FuelStop]
    total_gallons: float
    total_cost_usd: float
    average_price_per_gallon: float


def haversine_miles(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    lat1_r, lon1_r = math.radians(lat1), math.radians(lon1)
    lat2_r, lon2_r = math.radians(lat2), math.radians(lon2)
    dlat = lat2_r - lat1_r
    dlon = lon2_r - lon1_r
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1_r) * math.cos(lat2_r) * math.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * math.asin(math.sqrt(a))


def _cell_key(lat: float, lon: float) -> tuple[int, int]:
    return (math.floor(lat / GRID_CELL_DEGREES), math.floor(lon / GRID_CELL_DEGREES))


@lru_cache(maxsize=1)
def _load_station_grid() -> dict[tuple[int, int], list[dict]]:
    """Load all fuel stations once into a lightweight spatial grid in memory."""
    grid: dict[tuple[int, int], list[dict]] = defaultdict(list)
    rows = FuelStation.objects.values(
        'opis_id', 'name', 'address', 'city', 'state', 'retail_price', 'latitude', 'longitude'
    )
    for row in rows:
        row['retail_price'] = float(row['retail_price'])
        grid[_cell_key(row['latitude'], row['longitude'])].append(row)
    return dict(grid)


def clear_station_cache() -> None:
    _load_station_grid.cache_clear()


def simplify_route_coordinates(coordinates: list[list[float]], max_points: int = 400) -> list[list[float]]:
    """Downsample a dense polyline for lightweight JSON responses and fast map rendering."""
    total = len(coordinates)
    if total <= max_points:
        return coordinates
    step = (total - 1) / (max_points - 1)
    sampled = [coordinates[round(i * step)] for i in range(max_points - 1)]
    sampled.append(coordinates[-1])
    return sampled


def _sample_route(coordinates: list[list[float]], total_distance_miles: float) -> list[tuple[float, float, float]]:
    """Sample route polyline roughly every 5 miles and align mile markers with OSRM distance."""
    if not coordinates:
        return []

    raw_samples: list[tuple[float, float, float]] = []
    cumulative = 0.0
    prev_lon, prev_lat = coordinates[0]
    raw_samples.append((0.0, prev_lat, prev_lon))
    last_kept = 0.0

    for lon, lat in coordinates[1:]:
        cumulative += haversine_miles(prev_lat, prev_lon, lat, lon)
        if cumulative - last_kept >= ROUTE_SAMPLE_STEP_MILES:
            raw_samples.append((cumulative, lat, lon))
            last_kept = cumulative
        prev_lon, prev_lat = lon, lat

    end_lon, end_lat = coordinates[-1]
    if raw_samples[-1][0] != cumulative:
        raw_samples.append((cumulative, end_lat, end_lon))

    if cumulative <= 0:
        return [(0.0, raw_samples[0][1], raw_samples[0][2])]

    scale = total_distance_miles / cumulative
    return [(mile * scale, lat, lon) for mile, lat, lon in raw_samples]


def find_stations_along_route(
    coordinates: list[list[float]],
    total_distance_miles: float,
    max_detour_miles: float = DEFAULT_CORRIDOR_MILES,
) -> list[StationCandidate]:
    """Return cheapest fuel stations within `max_detour_miles` of the route, ordered by mile marker."""
    samples = _sample_route(coordinates, total_distance_miles)
    if not samples:
        return []

    station_grid = _load_station_grid()
    if not station_grid:
        return []

    route_cells: dict[tuple[int, int], list[tuple[float, float, float]]] = defaultdict(list)
    for sample in samples:
        route_cells[_cell_key(sample[1], sample[2])].append(sample)

    cell_radius = max(1, math.ceil(max_detour_miles / 12.0))
    touched_station_cells: set[tuple[int, int]] = set()
    for cy, cx in route_cells:
        for dy in range(-cell_radius, cell_radius + 1):
            for dx in range(-cell_radius, cell_radius + 1):
                touched_station_cells.add((cy + dy, cx + dx))

    best_by_mile: dict[int, StationCandidate] = {}

    for cell in touched_station_cells:
        stations = station_grid.get(cell)
        if not stations:
            continue

        nearby_samples = []
        cy, cx = cell
        for dy in range(-cell_radius, cell_radius + 1):
            for dx in range(-cell_radius, cell_radius + 1):
                pts = route_cells.get((cy + dy, cx + dx))
                if pts:
                    nearby_samples.extend(pts)

        if not nearby_samples:
            continue

        for st in stations:
            st_lat, st_lon = st['latitude'], st['longitude']
            best_dist = float('inf')
            best_mile = 0.0
            for mile, r_lat, r_lon in nearby_samples:
                d = haversine_miles(st_lat, st_lon, r_lat, r_lon)
                if d < best_dist:
                    best_dist = d
                    best_mile = mile

            if best_dist > max_detour_miles:
                continue

            mile_bucket = round(best_mile)
            existing = best_by_mile.get(mile_bucket)
            if existing and (
                existing.retail_price < st['retail_price']
                or (existing.retail_price == st['retail_price'] and existing.distance_from_route <= best_dist)
            ):
                continue

            best_by_mile[mile_bucket] = StationCandidate(
                opis_id=st['opis_id'],
                name=st['name'],
                address=st['address'],
                city=st['city'],
                state=st['state'],
                retail_price=st['retail_price'],
                latitude=st_lat,
                longitude=st_lon,
                mile_marker=round(best_mile, 2),
                distance_from_route=round(best_dist, 2),
            )

    return sorted(best_by_mile.values(), key=lambda s: s.mile_marker)


def plan_optimal_fuel_stops(
    stations: list[StationCandidate],
    total_distance_miles: float,
    max_range_miles: float | None = None,
    mpg: float | None = None,
) -> FuelPlan:
    """
    Cost-effective refueling along a route using greedy lookahead:
    - For trips within a single tank (`<= max_range_miles`), refuel once at the cheapest station.
    - For longer trips, start near the origin and look ahead up to `max_range_miles`:
      1. If a cheaper station is reachable (preferring legs >= MIN_PRACTICAL_LEG_MILES),
         buy just enough fuel to reach it.
      2. Otherwise, if the finish is reachable, buy only enough fuel to finish.
      3. Otherwise, fill the tank completely and drive to the cheapest reachable station ahead.
    """
    max_range = max_range_miles or settings.VEHICLE_MAX_RANGE_MILES
    vehicle_mpg = mpg or settings.VEHICLE_MPG

    if total_distance_miles <= 0:
        return FuelPlan(stops=[], total_gallons=0.0, total_cost_usd=0.0, average_price_per_gallon=0.0)

    if not stations:
        raise FuelOptimizationError('No fuel stations found along this route.')

    # Short trip within one tank: refuel once at the cheapest station along the route.
    if total_distance_miles <= max_range:
        cheapest = min(stations, key=lambda s: s.retail_price)
        gallons = round(total_distance_miles / vehicle_mpg, 2)
        cost = round(gallons * cheapest.retail_price, 2)
        return FuelPlan(
            stops=[FuelStop(station=cheapest, gallons=gallons, cost_usd=cost)],
            total_gallons=gallons,
            total_cost_usd=cost,
            average_price_per_gallon=round(cheapest.retail_price, 4),
        )

    # Pick the cheapest station near the start (within START_SEARCH_MILES, or first reachable).
    near_start = [i for i, s in enumerate(stations) if s.mile_marker <= START_SEARCH_MILES]
    if near_start:
        curr_idx = min(near_start, key=lambda i: stations[i].retail_price)
    elif stations[0].mile_marker <= max_range:
        curr_idx = 0
    else:
        raise FuelOptimizationError('No fuel station is reachable within vehicle range from the start.')

    # Carry the initial miles from origin -> first stop so total gallons equal total_distance / mpg.
    unpaid_initial_miles = stations[curr_idx].mile_marker
    fuel_miles = 0.0
    stops: list[FuelStop] = []

    while True:
        curr = stations[curr_idx]
        remaining_to_finish = total_distance_miles - curr.mile_marker

        reachable = [
            i for i in range(curr_idx + 1, len(stations))
            if 0 < (stations[i].mile_marker - curr.mile_marker) <= max_range
        ]
        # Prefer stations at least MIN_PRACTICAL_LEG_MILES ahead so stops stay realistic.
        practical = [
            i for i in reachable
            if (stations[i].mile_marker - curr.mile_marker) >= MIN_PRACTICAL_LEG_MILES
        ]
        search_pool = practical if practical else reachable

        first_cheaper = next((i for i in search_pool if stations[i].retail_price < curr.retail_price), None)

        if first_cheaper is not None:
            needed_miles = stations[first_cheaper].mile_marker - curr.mile_marker
            drive_buy = max(0.0, needed_miles - fuel_miles)
            extra = min(unpaid_initial_miles, max(0.0, max_range - drive_buy))
            buy_miles = drive_buy + extra
            unpaid_initial_miles -= extra

            if buy_miles > 0:
                gallons = buy_miles / vehicle_mpg
                stops.append(FuelStop(
                    station=curr,
                    gallons=round(gallons, 2),
                    cost_usd=round(gallons * curr.retail_price, 2),
                ))
            fuel_miles = max(0.0, fuel_miles - needed_miles)
            curr_idx = first_cheaper
            continue

        if remaining_to_finish <= max_range:
            drive_buy = max(0.0, remaining_to_finish - fuel_miles)
            buy_miles = drive_buy + unpaid_initial_miles
            unpaid_initial_miles = 0.0

            if buy_miles > 0:
                gallons = buy_miles / vehicle_mpg
                stops.append(FuelStop(
                    station=curr,
                    gallons=round(gallons, 2),
                    cost_usd=round(gallons * curr.retail_price, 2),
                ))
            break

        if not reachable:
            raise FuelOptimizationError(
                f'No reachable fuel station within {int(max_range)} miles after '
                f'{curr.city}, {curr.state} (mile {curr.mile_marker}).'
            )

        # Current station is the cheapest within range -> fill tank to full capacity.
        drive_buy = max_range - fuel_miles
        extra = min(unpaid_initial_miles, max(0.0, max_range - drive_buy))
        buy_miles = drive_buy + extra
        unpaid_initial_miles -= extra

        gallons = buy_miles / vehicle_mpg
        stops.append(FuelStop(
            station=curr,
            gallons=round(gallons, 2),
            cost_usd=round(gallons * curr.retail_price, 2),
        ))

        next_idx = min(search_pool, key=lambda i: stations[i].retail_price)
        fuel_miles = max_range - (stations[next_idx].mile_marker - curr.mile_marker)
        curr_idx = next_idx

    total_gallons = round(sum(s.gallons for s in stops), 2)
    total_cost = round(sum(s.cost_usd for s in stops), 2)
    avg_price = round(total_cost / total_gallons, 4) if total_gallons > 0 else 0.0

    return FuelPlan(
        stops=stops,
        total_gallons=total_gallons,
        total_cost_usd=total_cost,
        average_price_per_gallon=avg_price,
    )


def optimize_route_fuel(coordinates: list[list[float]], total_distance_miles: float) -> FuelPlan:
    """Find corridor stations and compute optimal stops, widening the search corridor if needed."""
    stations = find_stations_along_route(coordinates, total_distance_miles, DEFAULT_CORRIDOR_MILES)
    try:
        return plan_optimal_fuel_stops(stations, total_distance_miles)
    except FuelOptimizationError:
        wider_stations = find_stations_along_route(coordinates, total_distance_miles, WIDE_CORRIDOR_MILES)
        return plan_optimal_fuel_stops(wider_stations, total_distance_miles)
