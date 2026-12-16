import csv
import re
from functools import lru_cache

from django.conf import settings

US_STATE_NAMES = {
    'alabama': 'AL', 'alaska': 'AK', 'arizona': 'AZ', 'arkansas': 'AR',
    'california': 'CA', 'colorado': 'CO', 'connecticut': 'CT', 'delaware': 'DE',
    'florida': 'FL', 'georgia': 'GA', 'hawaii': 'HI', 'idaho': 'ID',
    'illinois': 'IL', 'indiana': 'IN', 'iowa': 'IA', 'kansas': 'KS',
    'kentucky': 'KY', 'louisiana': 'LA', 'maine': 'ME', 'maryland': 'MD',
    'massachusetts': 'MA', 'michigan': 'MI', 'minnesota': 'MN', 'mississippi': 'MS',
    'missouri': 'MO', 'montana': 'MT', 'nebraska': 'NE', 'nevada': 'NV',
    'new hampshire': 'NH', 'new jersey': 'NJ', 'new mexico': 'NM', 'new york': 'NY',
    'north carolina': 'NC', 'north dakota': 'ND', 'ohio': 'OH', 'oklahoma': 'OK',
    'oregon': 'OR', 'pennsylvania': 'PA', 'rhode island': 'RI', 'south carolina': 'SC',
    'south dakota': 'SD', 'tennessee': 'TN', 'texas': 'TX', 'utah': 'UT',
    'vermont': 'VT', 'virginia': 'VA', 'washington': 'WA', 'west virginia': 'WV',
    'wisconsin': 'WI', 'wyoming': 'WY', 'district of columbia': 'DC',
}

US_STATES = set(US_STATE_NAMES.values())


def normalize_city(name: str) -> str:
    return re.sub(r'[^a-z0-9]', '', name.lower())


def parse_state_code(raw: str) -> str | None:
    cleaned = raw.strip()
    upper = cleaned.upper()
    if upper in US_STATES:
        return upper
    return US_STATE_NAMES.get(cleaned.lower())


@lru_cache(maxsize=1)
def load_us_cities() -> dict[tuple[str, str], tuple[float, float]]:
    """Return a mapping of (normalized_city, state_code) -> (latitude, longitude)."""
    lookup = {}
    with open(settings.US_CITIES_CSV, encoding='utf-8') as f:
        for row in csv.DictReader(f):
            key = (normalize_city(row['city']), row['state'].strip().upper())
            lookup[key] = (float(row['latitude']), float(row['longitude']))
    return lookup
