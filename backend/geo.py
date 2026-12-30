"""Area geometry and conservative coordinate parsing."""
import math
import re
from urllib.parse import unquote

MAX_QUERIES = 1000

def contains(point, polygon):
    y, x = point
    hit = False
    for i, (ay, ax) in enumerate(polygon):
        by, bx = polygon[(i + 1) % len(polygon)]
        cross = (x-ax)*(by-ay)-(y-ay)*(bx-ax)
        if abs(cross) < 1e-12 and min(ax,bx)-1e-10 <= x <= max(ax,bx)+1e-10 and min(ay,by)-1e-10 <= y <= max(ay,by)+1e-10:
            return True
        if (ay > y) != (by > y) and x < (bx-ax)*(y-ay)/(by-ay)+ax:
            hit = not hit
    return hit

def validate_polygon(poly):
    if not 3 <= len(poly) <= 100:
        raise ValueError("Draw an area with 3–100 vertices.")
    if any(not (-85 < y < 85 and -180 <= x <= 180) for y,x in poly):
        raise ValueError("Invalid map coordinates.")
    if len(set(map(tuple, poly))) < 3:
        raise ValueError("Draw a valid area.")
    area = abs(sum(x*poly[(i+1)%len(poly)][0] - y*poly[(i+1)%len(poly)][1] for i,(y,x) in enumerate(poly))) / 2
    if area < 1e-12:
        raise ValueError("The area is too small or invalid.")
    if max(x for y,x in poly)-min(x for y,x in poly) > 180:
        raise ValueError("Areas crossing the international date line are not supported.")

def grid(poly, metres, keywords_count=1):
    validate_polygon(poly)
    if not 100 <= metres <= 5000:
        raise ValueError("Grid size must be 100–5,000 m.")
    ys, xs = zip(*poly)
    lat_step = metres / 111320
    lng_step = metres / (111320 * math.cos(math.radians((min(ys)+max(ys))/2)))
    rows = max(1, math.ceil((max(ys)-min(ys))/lat_step))
    cols = max(1, math.ceil((max(xs)-min(xs))/lng_step))
    if rows*cols*keywords_count > MAX_QUERIES:
        raise ValueError(f"Area requires more than {MAX_QUERIES} search queries. Choose a smaller area, larger grid or fewer keywords.")
    dy, dx = (max(ys)-min(ys))/rows, (max(xs)-min(xs))/cols
    # Include the bounding rectangle, even edge cells of narrow polygons;
    # exact polygon membership is checked for every result later.
    return [(min(ys)+(r+.5)*dy, min(xs)+(c+.5)*dx) for r in range(rows) for c in range(cols)]

def parse_place(url):
    """Use place-specific coordinates, never the map viewport's @lat,lng."""
    url = unquote(url or "")
    if "/maps/place/" not in url:
        return None
    pairs = re.findall(r"!8m2!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)", url)
    if not pairs:
        pairs = re.findall(r"!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)", url)
    if not pairs:
        return None
    y, x = map(float, pairs[-1])
    return (y,x) if -90 <= y <= 90 and -180 <= x <= 180 else None

def place_key(url):
    url = unquote(url or "")
    match = re.search(r"!1s(0x[0-9a-f]+:0x[0-9a-f]+|ChI[A-Za-z0-9_-]+)", url, re.I)
    return match.group(1).lower() if match else ""

def zoom_for(metres, latitude):
    return min(20, max(10, round(math.log2(156543.03*math.cos(math.radians(latitude))*650/metres))))
