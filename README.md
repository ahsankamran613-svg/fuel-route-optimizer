# Fuel Route Optimizer API

A Django REST API that plans cost-effective fuel stops for USA road trips using the provided truckstop fuel price dataset and the free public OSRM routing API.

Given a start and finish location in the USA, the API returns:
- Route summary (distance, duration, coordinates)
- Optimal fuel stops along the route (respecting a 500-mile max vehicle range)
- Total fuel consumption and fuel cost (assuming 10 MPG)
- A clickable `map_url` rendering an interactive Leaflet/OpenStreetMap view of the route and stops
- Standard GeoJSON (`route_geojson`) with the route line and stop markers

## Tech Stack

- Python 3.12
- Django 6.1 + Django REST Framework
- SQLite (local database for cleaned US fuel stations)
- OSRM public routing API (`router.project-osrm.org`) — no API key required
- Leaflet.js + OpenStreetMap for the interactive route map

## Setup & Run Locally

```bash
# 1. Create and activate a virtual environment
python -m venv .venv
# Windows (PowerShell)
.\.venv\Scripts\Activate.ps1
# macOS / Linux
source .venv/bin/activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Run migrations
python manage.py migrate

# 4. Clean and load USA fuel stations into the database (~2 seconds, offline)
python manage.py load_fuel_stations

# 5. Start the development server
python manage.py runserver
```

## API Usage

### `POST /api/route/`

**Request Body:**

```json
{
  "start": "New York, NY",
  "finish": "Los Angeles, CA"
}
```

Supported location formats:
- `"City, ST"` (e.g., `"Austin, TX"`, `"New York, NY"`)
- `"City, State"` (e.g., `"Austin, Texas"`)
- `"latitude, longitude"` within the USA
- Full US street addresses (resolved via OpenStreetMap Nominatim as fallback)

**Sample Response (truncated):**

```json
{
  "route": {
    "start": { "label": "New York, NY", "latitude": 40.75919, "longitude": -73.98172 },
    "finish": { "label": "Los Angeles, CA", "latitude": 34.03372, "longitude": -118.28135 },
    "distance_miles": 2798.99,
    "duration_hours": 49.79
  },
  "fuel_summary": {
    "total_fuel_gallons": 279.89,
    "total_fuel_cost_usd": 853.57,
    "average_price_per_gallon": 3.0497,
    "mpg": 10.0,
    "max_range_miles": 500.0,
    "total_stops": 9
  },
  "fuel_stops": [
    {
      "stop_number": 1,
      "opis_id": 65620,
      "name": "7-ELEVEN #40084",
      "address": "429 Bergen Blvd",
      "city": "Palisades Park",
      "state": "NJ",
      "latitude": 40.84815,
      "longitude": -73.99708,
      "mile_marker": 5.0,
      "distance_from_route_miles": 2.34,
      "price_per_gallon": 3.099,
      "gallons_purchased": 39.32,
      "cost_usd": 121.86
    }
  ],
  "map_url": "http://127.0.0.1:8000/api/route/map/3097c9188fc6/",
  "route_geojson": {
    "type": "FeatureCollection",
    "features": []
  }
}
```

Open `map_url` in a browser to view the route and numbered fuel stop markers on an interactive map.

## Design Notes

- **Minimal external API calls:** All 6,626 unique US stations are cleaned, deduplicated (keeping the lowest retail price per OPIS ID), and geocoded offline via `data/us_cities.csv` when running `load_fuel_stations`. City-to-city requests resolve start/finish locally and make **1 single call** to OSRM using compressed polyline geometry.
- **Fast spatial lookup:** Stations are indexed once in memory into a `0.25`-degree spatial grid (~17 mi cells). Only stations within 15 miles of the sampled route corridor are scanned (widening to 35 miles on sparse stretches), keeping optimization under ~40ms for coast-to-coast trips.
- **Cost-effective refueling:** Uses a greedy lookahead algorithm under the 500-mile range / 10 MPG constraints — buying just enough fuel to reach a cheaper station ahead, or filling up completely when the current station is the cheapest within range. A minimum practical leg threshold avoids tiny 1–2 gallon micro-stops.

## Running Tests

```bash
python manage.py test
```
