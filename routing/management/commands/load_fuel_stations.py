import csv
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from routing.models import FuelStation
from routing.services.cities import US_STATES, load_us_cities, normalize_city


class Command(BaseCommand):
    help = 'Clean and load USA fuel stations from the assessment CSV into the database.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--csv',
            default=str(settings.FUEL_DATA_CSV),
            help='Path to the fuel prices CSV file.',
        )

    def handle(self, *args, **options):
        csv_path = options['csv']
        city_coords = load_us_cities()

        # Deduplicate by OPIS ID and keep the lowest retail price per station.
        stations_by_id = {}
        skipped_non_us = 0
        skipped_invalid = 0

        with open(csv_path, encoding='utf-8') as f:
            for row in csv.DictReader(f):
                state = row['State'].strip().upper()
                if state not in US_STATES:
                    skipped_non_us += 1
                    continue

                try:
                    opis_id = int(row['OPIS Truckstop ID'].strip())
                    price = Decimal(row['Retail Price'].strip()).quantize(Decimal('0.0001'))
                except (ValueError, InvalidOperation):
                    skipped_invalid += 1
                    continue

                city = row['City'].strip()
                coords = city_coords.get((normalize_city(city), state))
                if not coords:
                    skipped_invalid += 1
                    continue

                existing = stations_by_id.get(opis_id)
                if existing and existing.retail_price <= price:
                    continue

                rack_raw = row['Rack ID'].strip()
                rack_id = int(rack_raw) if rack_raw.isdigit() else None

                stations_by_id[opis_id] = FuelStation(
                    opis_id=opis_id,
                    name=row['Truckstop Name'].strip(),
                    address=row['Address'].strip(),
                    city=city,
                    state=state,
                    rack_id=rack_id,
                    retail_price=price,
                    latitude=coords[0],
                    longitude=coords[1],
                )

        stations = list(stations_by_id.values())

        with transaction.atomic():
            FuelStation.objects.all().delete()
            FuelStation.objects.bulk_create(stations, batch_size=1000)

        self.stdout.write(
            self.style.SUCCESS(
                f'Loaded {len(stations)} US fuel stations '
                f'(skipped {skipped_non_us} non-US rows, {skipped_invalid} invalid/unmatched).'
            )
        )
