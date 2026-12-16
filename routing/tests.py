from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from routing.models import FuelStation
from routing.services.directions import (
    LocationError,
    ResolvedLocation,
    RouteData,
    resolve_us_location,
)
from routing.services.optimizer import (
    FuelOptimizationError,
    StationCandidate,
    clear_station_cache,
    plan_optimal_fuel_stops,
)


def _make_station(opis_id, mile, price, city='Testville', state='TX'):
    return StationCandidate(
        opis_id=opis_id,
        name=f'Station {opis_id}',
        address='I-10 Exit 1',
        city=city,
        state=state,
        retail_price=price,
        latitude=30.0,
        longitude=-97.0,
        mile_marker=mile,
        distance_from_route=1.0,
    )


class FuelOptimizerTests(TestCase):
    def test_short_trip_picks_single_cheapest_station(self):
        stations = [
            _make_station(1, mile=10.0, price=3.50),
            _make_station(2, mile=120.0, price=2.80),
            _make_station(3, mile=210.0, price=3.10),
        ]
        plan = plan_optimal_fuel_stops(stations, total_distance_miles=250.0)

        self.assertEqual(len(plan.stops), 1)
        self.assertEqual(plan.stops[0].station.opis_id, 2)
        self.assertEqual(plan.total_gallons, 25.0)
        self.assertEqual(plan.total_cost_usd, 70.0)

    def test_buys_only_enough_fuel_to_reach_cheaper_station_ahead(self):
        stations = [
            _make_station(1, mile=0.0, price=4.00),
            _make_station(2, mile=300.0, price=2.50),
            _make_station(3, mile=600.0, price=3.20),
        ]
        plan = plan_optimal_fuel_stops(stations, total_distance_miles=700.0)

        self.assertEqual(len(plan.stops), 2)
        # Expensive start: buy only 30 gal (300 mi) to reach the $2.50 station.
        self.assertEqual(plan.stops[0].station.opis_id, 1)
        self.assertEqual(plan.stops[0].gallons, 30.0)
        # Cheap station at mile 300: finish is 400 mi away (within 500 mi), buy 40 gal.
        self.assertEqual(plan.stops[1].station.opis_id, 2)
        self.assertEqual(plan.stops[1].gallons, 40.0)
        self.assertEqual(plan.total_gallons, 70.0)
        self.assertEqual(plan.total_cost_usd, 220.0)

    def test_fills_full_tank_at_cheapest_station_in_range(self):
        stations = [
            _make_station(1, mile=0.0, price=2.50),
            _make_station(2, mile=350.0, price=3.50),
            _make_station(3, mile=650.0, price=3.80),
        ]
        plan = plan_optimal_fuel_stops(stations, total_distance_miles=800.0)

        # Mile 0 is cheapest within 500 mi -> fill full 50 gal, arrive at mile 350 with 150 mi left.
        self.assertEqual(plan.stops[0].station.opis_id, 1)
        self.assertEqual(plan.stops[0].gallons, 50.0)
        # Mile 350 -> finish is 450 mi away, 150 mi already in tank -> buy 30 gal.
        self.assertEqual(plan.stops[1].station.opis_id, 2)
        self.assertEqual(plan.stops[1].gallons, 30.0)
        self.assertEqual(plan.total_gallons, 80.0)
        self.assertEqual(plan.total_cost_usd, 230.0)

    def test_raises_when_gap_exceeds_vehicle_range(self):
        stations = [
            _make_station(1, mile=0.0, price=3.00),
            _make_station(2, mile=600.0, price=3.00),
        ]
        with self.assertRaises(FuelOptimizationError):
            plan_optimal_fuel_stops(stations, total_distance_miles=900.0)


class LocationResolutionTests(TestCase):
    def test_local_city_lookup_supports_code_full_state_and_usa_suffix(self):
        ny = resolve_us_location('New York, NY')
        austin = resolve_us_location('Austin, Texas')
        chicago = resolve_us_location('Chicago, IL, USA')

        self.assertAlmostEqual(ny.latitude, 40.7, delta=0.3)
        self.assertAlmostEqual(austin.latitude, 30.3, delta=0.3)
        self.assertAlmostEqual(chicago.latitude, 41.8, delta=0.3)

    def test_rejects_coordinates_outside_usa(self):
        with self.assertRaises(LocationError):
            resolve_us_location('51.5074, -0.1278')  # London, UK


class RouteApiTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        clear_station_cache()
        FuelStation.objects.create(
            opis_id=101,
            name='Start Truck Stop',
            address='I-35 Exit 1',
            city='Austin',
            state='TX',
            retail_price=Decimal('3.1000'),
            latitude=30.2672,
            longitude=-97.7431,
        )
        FuelStation.objects.create(
            opis_id=102,
            name='Midway Fuel',
            address='I-35 Exit 200',
            city='Waco',
            state='TX',
            retail_price=Decimal('2.8000'),
            latitude=31.5493,
            longitude=-97.1467,
        )
        clear_station_cache()

    def tearDown(self):
        clear_station_cache()

    @patch('routing.views.fetch_route')
    def test_post_route_returns_plan_geojson_and_working_map(self, mock_fetch_route):
        mock_fetch_route.return_value = RouteData(
            start=ResolvedLocation('Austin, TX', 30.2672, -97.7431),
            finish=ResolvedLocation('Dallas, TX', 32.7767, -96.7970),
            distance_miles=195.0,
            duration_hours=3.2,
            coordinates=[
                [-97.7431, 30.2672],
                [-97.1467, 31.5493],
                [-96.7970, 32.7767],
            ],
        )

        url = reverse('route-optimize')
        response = self.client.post(
            url,
            {'start': 'Austin, TX', 'finish': 'Dallas, TX'},
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['route']['distance_miles'], 195.0)
        self.assertEqual(body['fuel_summary']['total_fuel_gallons'], 19.5)
        self.assertEqual(body['fuel_summary']['total_fuel_cost_usd'], 54.6)
        self.assertEqual(len(body['fuel_stops']), 1)
        self.assertEqual(body['fuel_stops'][0]['name'], 'Midway Fuel')
        self.assertEqual(body['route_geojson']['type'], 'FeatureCollection')
        self.assertIn('/api/route/map/', body['map_url'])

        # Verify the generated map URL renders HTML successfully.
        map_path = body['map_url'].split('http://testserver')[-1]
        map_resp = self.client.get(map_path)
        self.assertEqual(map_resp.status_code, 200)
        self.assertContains(map_resp, 'Midway Fuel')

    def test_validation_rejects_missing_or_identical_locations(self):
        url = reverse('route-optimize')

        missing = self.client.post(url, {'start': 'Austin, TX'}, format='json')
        self.assertEqual(missing.status_code, 400)

        same = self.client.post(url, {'start': 'Austin, TX', 'finish': 'austin, tx'}, format='json')
        self.assertEqual(same.status_code, 400)

    def test_unknown_map_id_returns_404(self):
        resp = self.client.get(reverse('route-map', args=['doesnotexist']))
        self.assertEqual(resp.status_code, 404)
