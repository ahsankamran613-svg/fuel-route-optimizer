from dataclasses import dataclass

import requests
from django.conf import settings

from .cities import load_us_cities, normalize_city, parse_state_code

METERS_PER_MILE = 1609.344
REQUEST_TIMEOUT_SECONDS = 15
NOMINATIM_URL = 'https://nominatim.openstreetmap.org/search'
USER_AGENT = 'fuel-route-optimizer/1.0'

# Contiguous US + Alaska + Hawaii rough bounds for sanity validation.
US_LAT_RANGE = (18.5, 71.5)
US_LON_RANGE = (-180.0, -66.5)


class LocationError(Exception):
    """Raised when a start or finish location cannot be resolved within the USA."""


class RoutingError(Exception):
    """Raised when the external routing API fails or returns no drivable route."""


@dataclass
class ResolvedLocation:
    label: str
    latitude: float
    longitude: float


@dataclass
class RouteData:
    start: ResolvedLocation
    finish: ResolvedLocation
    distance_miles: float
    duration_hours: float
    coordinates: list[list[float]]  # [[lon, lat], ...]


def decode_polyline(encoded: str) -> list[list[float]]:
    """Decode an OSRM/Google encoded polyline string into [[lon, lat], ...] coordinates."""
    coords: list[list[float]] = []
    index = 0
    lat = 0
    lon = 0
    length = len(encoded)

    while index < length:
        for is_lon in (False, True):
            result = 0
            shift = 0
            while True:
                b = ord(encoded[index]) - 63
                index += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            delta = ~(result >> 1) if (result & 1) else (result >> 1)
            if is_lon:
                lon += delta
            else:
                lat += delta
        coords.append([lon / 1e5, lat / 1e5])

    return coords


def _in_us_bounds(lat: float, lon: float) -> bool:
    return US_LAT_RANGE[0] <= lat <= US_LAT_RANGE[1] and US_LON_RANGE[0] <= lon <= US_LON_RANGE[1]


def _try_parse_coordinates(text: str) -> ResolvedLocation | None:
    parts = [p.strip() for p in text.split(',')]
    if len(parts) != 2:
        return None
    try:
        lat, lon = float(parts[0]), float(parts[1])
    except ValueError:
        return None
    if not _in_us_bounds(lat, lon):
        raise LocationError(f'Coordinates "{text}" appear to be outside the USA.')
    return ResolvedLocation(label=f'{lat:.5f}, {lon:.5f}', latitude=lat, longitude=lon)


def _try_local_city_lookup(text: str) -> ResolvedLocation | None:
    cleaned = text.strip()
    parts = [p.strip() for p in cleaned.split(',') if p.strip()]
    if parts and parts[-1].lower() in ('usa', 'us', 'united states', 'united states of america'):
        parts = parts[:-1]

    if len(parts) != 2:
        return None

    city_part, state_part = parts[0], parts[1]
    state_code = parse_state_code(state_part)
    if not state_code:
        return None

    coords = load_us_cities().get((normalize_city(city_part), state_code))
    if not coords:
        return None

    return ResolvedLocation(
        label=f'{city_part}, {state_code}',
        latitude=coords[0],
        longitude=coords[1],
    )


def _geocode_nominatim(text: str) -> ResolvedLocation:
    try:
        response = requests.get(
            NOMINATIM_URL,
            params={'q': text, 'countrycodes': 'us', 'format': 'json', 'limit': 1},
            headers={'User-Agent': USER_AGENT},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        results = response.json()
    except requests.RequestException as exc:
        raise LocationError(f'Could not geocode location "{text}": {exc}') from exc

    if not results:
        raise LocationError(f'Location "{text}" could not be found within the USA.')

    top = results[0]
    lat, lon = float(top['lat']), float(top['lon'])
    if not _in_us_bounds(lat, lon):
        raise LocationError(f'Location "{text}" is outside the USA.')

    return ResolvedLocation(label=top.get('display_name', text), latitude=lat, longitude=lon)


def resolve_us_location(text: str) -> ResolvedLocation:
    """Resolve a US location string locally first, falling back to Nominatim for street addresses."""
    cleaned = text.strip()
    if not cleaned:
        raise LocationError('Location cannot be empty.')

    coord_match = _try_parse_coordinates(cleaned)
    if coord_match:
        return coord_match

    local_match = _try_local_city_lookup(cleaned)
    if local_match:
        return local_match

    return _geocode_nominatim(cleaned)


def fetch_route(start_text: str, finish_text: str) -> RouteData:
    """Resolve start/finish in the USA and fetch the driving route in a single OSRM API call."""
    start = resolve_us_location(start_text)
    finish = resolve_us_location(finish_text)

    url = (
        f'{settings.OSRM_BASE_URL.rstrip("/")}/route/v1/driving/'
        f'{start.longitude},{start.latitude};{finish.longitude},{finish.latitude}'
    )
    try:
        # Request compressed polyline to keep network transfer small while preserving full highway accuracy.
        response = requests.get(
            url,
            params={'overview': 'full', 'geometries': 'polyline'},
            headers={'User-Agent': USER_AGENT},
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        payload = response.json()
    except requests.RequestException as exc:
        raise RoutingError(f'Routing service request failed: {exc}') from exc

    if payload.get('code') != 'Ok' or not payload.get('routes'):
        raise RoutingError('No drivable route found between the specified USA locations.')

    route = payload['routes'][0]
    coordinates = decode_polyline(route['geometry'])
    return RouteData(
        start=start,
        finish=finish,
        distance_miles=route['distance'] / METERS_PER_MILE,
        duration_hours=route['duration'] / 3600.0,
        coordinates=coordinates,
    )
