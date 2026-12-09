#!/usr/bin/env python3
"""Find Google Street View PanoIDs by coordinate or bounding box."""

import argparse
from http.client import HTTPException
import json
import math
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener


TILE_COUNT = 2**17
MAX_TILE_LAT = math.degrees(math.atan(math.sinh(math.pi)))
EARTH_RADIUS_M = 6_371_008.8
COVERAGE_URL = (
    "https://www.google.com/maps/photometa/ac/v1?pb=!1m1!1smaps_sv.tactile"
    "!6m3!1i{x}!2i{y}!3i17!8b1"
)
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Firefox/131.0",
    "Referer": "https://www.google.com/",
    "Origin": "https://www.google.com",
}
# Match the input accepted by download-gsv.py.
PANOID_PATTERN = re.compile(r"[A-Za-z0-9_-]{10,128}")


def radius_bounds(lat, lon, radius):
    angle = radius / EARTH_RADIUS_M
    latitude = math.radians(lat)
    south = max(-90, lat - math.degrees(angle))
    north = min(90, lat + math.degrees(angle))
    if south == -90 or north == 90:
        return -180, south, 180, north
    longitude_ratio = math.sin(angle) / math.cos(latitude)
    longitude_delta = math.degrees(math.asin(min(1, longitude_ratio)))
    west = lon - longitude_delta
    east = lon + longitude_delta
    if west < -180:
        west += 360
    if east > 180:
        east -= 360
    return west, south, east, north


def distance_m(lat, lon, other_lat, other_lon):
    dlat = math.radians(other_lat - lat)
    dlon = math.radians(math.remainder(other_lon - lon, 360))
    haversine = (
        math.sin(dlat / 2)**2
        + math.cos(math.radians(lat)) * math.cos(math.radians(other_lat)) * math.sin(dlon / 2)**2
    )
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(min(1, haversine)))


def tile_index(value):
    return max(0, min(TILE_COUNT - 1, math.floor(value * TILE_COUNT)))


def tile_y(lat):
    latitude = math.radians(max(-MAX_TILE_LAT, min(lat, MAX_TILE_LAT)))
    return tile_index((1 - math.asinh(math.tan(latitude)) / math.pi) / 2)


def coverage_ranges(bounds):
    west, south, east, north = bounds
    west_x = tile_index((west + 180) / 360)
    east_x = tile_index((east + 180) / 360)
    if west <= east:
        columns = (range(west_x, east_x + 1),)
    elif west_x == east_x:
        # The bounds wrap around the globe and meet within one tile column.
        columns = (range(TILE_COUNT),)
    else:
        columns = (range(west_x, TILE_COUNT), range(east_x + 1))
    rows = range(tile_y(north), tile_y(south) + 1)
    return columns, rows


def parse_coverage_tile(body):
    data = json.loads(body.removeprefix(b")]}'"))
    if data is None:
        return
    if not isinstance(data, list) or len(data) < 2:
        raise ValueError("Google 返回了无法识别的覆盖瓦片格式")
    coverage = data[1]
    if coverage is None or coverage == []:
        return
    if not isinstance(coverage, list) or len(coverage) < 2:
        raise ValueError("Google 返回了无法识别的全景列表")
    rows = coverage[1]
    if rows is None:
        return
    if not isinstance(rows, list):
        raise ValueError("Google 返回了无法识别的全景列表")
    for row in rows:
        try:
            panorama = row[0]
            if panorama[0] == 1:
                continue
            panoid = panorama[0][1]
            lat, lon = panorama[2][0][2:4]
        except (IndexError, KeyError, TypeError, ValueError) as error:
            raise ValueError("Google 返回了无法识别的全景记录") from error
        if (isinstance(panoid, str) and PANOID_PATTERN.fullmatch(panoid) and not panoid.isdecimal()
                and type(lat) in (int, float) and -90 <= lat <= 90
                and type(lon) in (int, float) and -180 <= lon <= 180):
            yield panoid, lat, lon


def fetch_tile(opener, x, y, timeout):
    request = Request(COVERAGE_URL.format(x=x, y=y), headers=HEADERS)
    for attempt in range(3):
        try:
            with opener.open(request, timeout=timeout) as response:
                return response.read()
        except HTTPError as error:
            error.close()
            if attempt == 2 or (error.code != 408 and error.code < 500):
                raise
        except (OSError, HTTPException):
            if attempt == 2:
                raise
        time.sleep(0.5 * (attempt + 1))


def search_panoids(opener, bounds, point, radius, timeout):
    columns, rows = coverage_ranges(bounds)
    tile_total = sum(len(span) for span in columns) * len(rows)
    print(f"查询 {tile_total} 个街景覆盖瓦片", file=sys.stderr)
    west, south, east, north = bounds
    matches = {}
    for span in columns:
        for x in span:
            for y in rows:
                try:
                    body = fetch_tile(opener, x, y, timeout)
                    for panoid, lat, lon in parse_coverage_tile(body):
                        if point is not None:
                            distance = distance_m(*point, lat, lon)
                            if distance <= radius and distance < matches.get(panoid, math.inf):
                                matches[panoid] = distance
                        else:
                            within_lon = west <= lon <= east if west <= east else lon >= west or lon <= east
                            if south <= lat <= north and within_lon:
                                matches[panoid] = 0
                except (OSError, HTTPException, ValueError) as error:
                    raise ValueError(f"街景覆盖瓦片 17/{x}/{y} 查询失败（{error}）") from error
    return sorted(matches, key=lambda panoid: (matches[panoid], panoid))


def write_panoids(panoids, destination):
    lines = (f"{panoid}\n" for panoid in panoids)
    if destination is None:
        sys.stdout.writelines(lines)
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    output = NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", dir=destination.parent, suffix=".tmp", delete=False,
    )
    temporary = Path(output.name)
    try:
        with output:
            output.writelines(lines)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description="按坐标或经纬度边界框搜索 Google Street View PanoID")
    location = parser.add_mutually_exclusive_group(required=True)
    location.add_argument("--point", nargs=2, type=float, metavar=("LAT", "LON"), help="中心点的纬度和经度")
    location.add_argument("--bbox", nargs=4, type=float, metavar=("WEST", "SOUTH", "EAST", "NORTH"), help="西经度、南纬度、东经度、北纬度")
    parser.add_argument("--radius", type=float, help="点搜索半径，单位米，默认 50")
    parser.add_argument("-o", "--output", type=Path, help="TXT 输出路径，省略时写到标准输出")
    parser.add_argument("--timeout-secs", type=int, default=20, help="单次请求超时，默认 20 秒")
    parser.add_argument("--proxy-port", type=int, help="本地 HTTP 代理端口，默认读取系统代理设置")
    args = parser.parse_args()

    if args.point is not None:
        lat, lon = args.point
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            parser.error("--point 需要纬度 [-90, 90]、经度 [-180, 180]")
        radius = 50 if args.radius is None else args.radius
        if not (math.isfinite(radius) and radius > 0):
            parser.error("--radius 需要大于 0 的有限数值")
        bounds = radius_bounds(lat, lon, radius)
    else:
        if args.radius is not None:
            parser.error("--radius 需要和 --point 一起使用")
        west, south, east, north = args.bbox
        if not (-180 <= west <= 180 and -180 <= east <= 180 and -90 <= south <= north <= 90):
            parser.error("--bbox 的经度须在 [-180, 180]，南北纬度须在 [-90, 90] 且从南到北排列")
        bounds, radius = args.bbox, None
    if args.timeout_secs < 1:
        parser.error("--timeout-secs 需要大于 0")

    proxy = None
    if args.proxy_port is not None:
        if not 1 <= args.proxy_port <= 65535:
            parser.error("--proxy-port 需要 1 至 65535")
        url = f"http://127.0.0.1:{args.proxy_port}"
        proxy = {"http": url, "https": url}
    opener = build_opener(ProxyHandler(proxy))
    panoids = search_panoids(opener, bounds, args.point, radius, args.timeout_secs)
    write_panoids(panoids, args.output)
    print(f"找到 {len(panoids)} 个 PanoID", file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, ValueError) as error:
        sys.exit(str(error))
