import uuid

from django.conf import settings
from django.core.cache import cache
from django.http import Http404
from django.shortcuts import render
from django.urls import reverse
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .serializers import RouteRequestSerializer
from .services.directions import LocationError, RoutingError, fetch_route
from .services.optimizer import (
    FuelOptimizationError,
    optimize_route_fuel,
    simplify_route_coordinates,
)

MAP_CACHE_TTL_SECONDS = 3600


def _build_geojson(route, simplified_coords, fuel_stops_payload):
    features = [
        {
            'type': 'Feature',
            'properties': {
                'kind': 'route',
                'distance_miles': round(route.distance_miles, 2),
                'duration_hours': round(route.duration_hours, 2),
            },
            'geometry': {
                'type': 'LineString',
                'coordinates': simplified_coords,
            },
        },
        {
            'type': 'Feature',
            'properties': {'kind': 'start', 'label': route.start.label},
            'geometry': {
                'type': 'Point',
                'coordinates': [route.start.longitude, route.start.latitude],
            },
        },
        {
            'type': 'Feature',
            'properties': {'kind': 'finish', 'label': route.finish.label},
            'geometry': {
                'type': 'Point',
                'coordinates': [route.finish.longitude, route.finish.latitude],
            },
        },
    ]

    for stop in fuel_stops_payload:
        features.append({
            'type': 'Feature',
            'properties': {
                'kind': 'fuel_stop',
                'stop_number': stop['stop_number'],
                'name': stop['name'],
                'city': stop['city'],
                'state': stop['state'],
                'price_per_gallon': stop['price_per_gallon'],
                'gallons_purchased': stop['gallons_purchased'],
                'cost_usd': stop['cost_usd'],
            },
            'geometry': {
                'type': 'Point',
                'coordinates': [stop['longitude'], stop['latitude']],
            },
        })

    return {'type': 'FeatureCollection', 'features': features}


class RouteOptimizationView(APIView):
    """Return a USA driving route, optimal fuel stops, total fuel cost, GeoJSON, and a map URL."""

    def post(self, request):
        return self._handle_route_request(request, request.data)

    def get(self, request):
        if 'start' not in request.query_params and 'finish' not in request.query_params:
            return Response({
                'message': 'Send a POST request with JSON {"start": "New York, NY", "finish": "Los Angeles, CA"} '
                           'or GET with ?start=...&finish=... query parameters.',
            })
        return self._handle_route_request(request, request.query_params)

    def _handle_route_request(self, request, raw_data):
        serializer = RouteRequestSerializer(data=raw_data)
        serializer.is_valid(raise_exception=True)

        start_input = serializer.validated_data['start']
        finish_input = serializer.validated_data['finish']

        try:
            route = fetch_route(start_input, finish_input)
        except LocationError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except RoutingError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_502_BAD_GATEWAY)

        try:
            plan = optimize_route_fuel(route.coordinates, route.distance_miles)
        except FuelOptimizationError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_422_UNPROCESSABLE_ENTITY)

        fuel_stops_payload = [
            {
                'stop_number': idx,
                'opis_id': stop.station.opis_id,
                'name': stop.station.name,
                'address': stop.station.address,
                'city': stop.station.city,
                'state': stop.station.state,
                'latitude': stop.station.latitude,
                'longitude': stop.station.longitude,
                'mile_marker': stop.station.mile_marker,
                'distance_from_route_miles': stop.station.distance_from_route,
                'price_per_gallon': round(stop.station.retail_price, 4),
                'gallons_purchased': stop.gallons,
                'cost_usd': stop.cost_usd,
            }
            for idx, stop in enumerate(plan.stops, start=1)
        ]

        simplified_coords = simplify_route_coordinates(route.coordinates, max_points=400)
        geojson = _build_geojson(route, simplified_coords, fuel_stops_payload)

        route_summary = {
            'start': {
                'label': route.start.label,
                'latitude': route.start.latitude,
                'longitude': route.start.longitude,
            },
            'finish': {
                'label': route.finish.label,
                'latitude': route.finish.latitude,
                'longitude': route.finish.longitude,
            },
            'distance_miles': round(route.distance_miles, 2),
            'duration_hours': round(route.duration_hours, 2),
        }

        fuel_summary = {
            'total_fuel_gallons': plan.total_gallons,
            'total_fuel_cost_usd': plan.total_cost_usd,
            'average_price_per_gallon': plan.average_price_per_gallon,
            'mpg': settings.VEHICLE_MPG,
            'max_range_miles': settings.VEHICLE_MAX_RANGE_MILES,
            'total_stops': len(fuel_stops_payload),
        }

        route_id = uuid.uuid4().hex[:12]
        cache.set(
            f'route_map:{route_id}',
            {
                'route': route_summary,
                'fuel_summary': fuel_summary,
                'fuel_stops': fuel_stops_payload,
                'coordinates': simplified_coords,
            },
            timeout=MAP_CACHE_TTL_SECONDS,
        )
        map_url = request.build_absolute_uri(reverse('route-map', args=[route_id]))

        return Response({
            'route': route_summary,
            'fuel_summary': fuel_summary,
            'fuel_stops': fuel_stops_payload,
            'map_url': map_url,
            'route_geojson': geojson,
        })


def route_map_view(request, route_id):
    data = cache.get(f'route_map:{route_id}')
    if not data:
        raise Http404('Route map not found or expired. Please request the route again.')
    return render(request, 'routing/route_map.html', {'map_data': data})
