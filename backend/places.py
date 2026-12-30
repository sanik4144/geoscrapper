import csv
import io
import json
import time
import unicodedata
from dataclasses import asdict

from fastapi import HTTPException
from fastapi.responses import Response

from .geo import contains

FIELDS = ["name", "latitude", "longitude", "address", "phone", "rating", "url", "source_id", "created"]
MOSQUE_CATEGORIES = {"mosque", "masjid", "মসজিদ", "مسجد"}
NEARBY = 0.00013


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def normalize(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def prepare_results(places, polygon):
    accepted = []
    counts = {"outside": 0, "filtered": 0}
    for place in places:
        if not contains((place.latitude, place.longitude), polygon):
            counts["outside"] += 1
        elif normalize(place.category) not in MOSQUE_CATEGORIES:
            counts["filtered"] += 1
        else:
            accepted.append(dict(asdict(place), created=now()))
    return accepted, counts


def export_response(rows, fmt, filename, fields=FIELDS):
    if fmt not in {"csv", "json"}:
        raise HTTPException(404, "Unknown format")
    headers = {"Content-Disposition": f'attachment; filename="{filename}.{fmt}"'}
    entries = ({field: row.get(field, "") for field in fields} for row in rows)
    if fmt == "json":
        return Response(json.dumps(list(entries), ensure_ascii=False, indent=2),
                        media_type="application/json", headers=headers)
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    for row in entries:
        writer.writerow({
            key: "'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value
            for key, value in row.items()
        })
    return Response("\ufeff" + output.getvalue(), media_type="text/csv", headers=headers)
