#!/usr/bin/env python3
"""Standalone PanoOne Google Street View panorama downloader.

Requires Python 3.10 or newer.

    python3 -m pip install 'Pillow>=11'
    python3 download-gsv.py -i panoids.txt -o ./gsv-images

Based on src-tauri/src/core/download/google.rs and metadata.rs. Each
panorama is assembled from its Google photometa response and image tiles.
"""

import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import csv
from http.client import HTTPException
from io import BytesIO
import json
import math
import os
from pathlib import Path
import random
import re
import sys
from tempfile import NamedTemporaryFile
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener


PHOTO_META_URL = (
    "https://www.google.com/maps/photometa/v1?authuser=0&hl=en&gl=us&pb="
    "!1m4!1smaps_sv.tactile!11m2!2m1!1b1!2m2!1sen!2sus!3m3!1m2!1e2!2s{panoid}"
    "!4m57!1e1!1e2!1e3!1e4!1e5!1e6!1e8!1e12!2m1!1e1!4m1!1i48!5m1!1e1!5m1!1e2"
    "!6m1!1e1!6m1!1e2!9m36!1m3!1e2!2b1!3e2!1m3!1e2!2b0!3e3!1m3!1e3!2b1!3e2"
    "!1m3!1e3!2b0!3e3!1m3!1e8!2b0!3e3!1m3!1e1!2b0!3e3!1m3!1e4!2b0!3e3"
    "!1m3!1e10!2b1!3e2!1m3!1e10!2b0!3e3"
)
TILE_URL = (
    "https://streetviewpixels-pa.googleapis.com/v1/tile?cb_client=maps_sv.tactile"
    "&panoid={panoid}&zoom={zoom}&x={x}&y={y}"
)
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Firefox/131.0",
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
}
PANOID_PATTERN = re.compile(r"[A-Za-z0-9_-]{10,128}")
TILE_SIZE = 512
PANOID_KEYS = ("panoid", "pano_id", "panoId", "id")
MANIFEST_FIELDS = ("panoid", "status", "lat", "lon", "year", "month", "heading",
                   "width", "height", "zoom", "filename", "error")


def json_ids(value, allow_strings=True):
    if isinstance(value, str) and allow_strings:
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from json_ids(item, allow_strings)
    elif isinstance(value, dict):
        for key in ("uniquePanoIds", "unique_pano_ids"):
            ids = value.get(key)
            if isinstance(ids, list) and ids:
                yield from json_ids(ids)
                return
        for key, item in value.items():
            yield from json_ids(item, key in PANOID_KEYS or key == "panoids")


def file_ids(path):
    with path.open(encoding="utf-8-sig", newline="") as source:
        suffix = path.suffix.lower()
        if suffix == ".json":
            yield from json_ids(json.load(source))
        elif suffix == ".csv":
            reader = csv.DictReader(source, skipinitialspace=True)
            columns = {name.strip(): name for name in reader.fieldnames or []}
            column = next((columns[key] for key in PANOID_KEYS if key in columns), None)
            if column is None:
                raise ValueError(f"{path} 需要 panoid、pano_id、panoId 或 id 列")
            for row in reader:
                yield row[column] or ""
        else:
            yield from source


def collect_panoids(panoids, files):
    candidates = list(panoids)
    for path in files:
        candidates.extend(file_ids(path))
    result = {}
    invalid_count = 0
    for candidate in candidates:
        panoid = candidate.strip().strip("\"'")
        if not panoid or panoid.startswith("#"):
            continue
        if PANOID_PATTERN.fullmatch(panoid) and not panoid.isdecimal():
            result[panoid] = None
        else:
            invalid_count += 1
    if invalid_count:
        print(f"跳过 {invalid_count} 条格式无效的 PanoID", file=sys.stderr)
    return list(result)


def fetch(opener, url, timeout, attempts, decode=None):
    for attempt in range(attempts):
        try:
            with opener.open(Request(url, headers=HEADERS), timeout=timeout) as response:
                body = response.read()
            return decode(body) if decode else body
        except HTTPError as error:
            error.close()
            if error.code not in (408, 429) and error.code < 500:
                raise
            last_error = error
        except (OSError, HTTPException, ValueError) as error:
            last_error = error
        if attempt + 1 < attempts:
            delay = 0.4 * (attempt + 1)
            time.sleep(delay + random.uniform(0, delay / 2))
    raise last_error


def panorama_metadata(body, requested_zoom, resize):
    try:
        # Google photometa prefixes its JSON array with an anti-XSSI marker.
        pano = json.loads(body.removeprefix(b")]}'\n"))[1][0]
        if pano is None:
            raise ValueError("Google 未返回此 PanoID 的全景")
        levels = pano[2][3][0]
        sizes = {}
        for zoom, level in enumerate(levels):
            if level and level[0] and len(level[0]) >= 2:
                height, width = level[0][:2]
                if type(width) is int and type(height) is int and min(width, height) > 0:
                    sizes[zoom] = (width, height)
        if not sizes:
            raise ValueError("没有可用的图像尺寸")
        zoom = requested_zoom
        if zoom == "auto":
            ordered = sorted(sizes, key=lambda level: (math.prod(sizes[level]), level))
            zoom = ordered[-1]
            if resize:
                target_width, target_height = resize
                for level in ordered:
                    width, height = sizes[level]
                    if width >= target_width and height >= target_height:
                        zoom = level
                        break
        if zoom not in sizes:
            raise ValueError(f"没有 zoom {zoom}，可用级别 {sorted(sizes)}")
        position = pano[5][0][1]
        lat, lon = position[0][2:4]
        heading = int((180 - position[2][0]) % 360 + 0.5)
        if not (abs(lat) <= 90 and abs(lon) <= 180):
            raise ValueError("无效的坐标")
    except (IndexError, KeyError, TypeError, ValueError, OverflowError) as error:
        raise ValueError(f"无法解析全景元数据（{error}）") from error
    try:
        year, month = pano[6][7][:2]
        if type(year) is not int or type(month) is not int:
            year, month = 2000, 0
    except (IndexError, KeyError, TypeError, ValueError):
        year, month = 2000, 0
    return sizes[zoom], {
        "zoom": zoom, "lat": f"{lat:.8f}", "lon": f"{lon:.8f}",
        "year": year, "month": f"{month:02d}", "heading": heading,
    }


def stitch_panorama(image_api, opener, pool, template, panoid, zoom, size, args):
    width, height = size
    canvas = image_api.new("RGB", size)

    def download_tile(left, top):
        def decode(body):
            with image_api.open(BytesIO(body)) as tile:
                needed = min(TILE_SIZE, width - left), min(TILE_SIZE, height - top)
                if tile.width < needed[0] or tile.height < needed[1]:
                    raise ValueError(f"瓦片尺寸 {tile.size} 小于 {needed}")
                return tile.convert("RGB")

        x, y = left // TILE_SIZE, top // TILE_SIZE
        url = template.format(panoid=panoid, zoom=zoom, x=x, y=y)
        try:
            return fetch(opener, url, args.timeout_secs, args.tile_retries, decode)
        except (OSError, HTTPException, ValueError, image_api.DecompressionBombError) as error:
            raise ValueError(f"瓦片 ({x}, {y}) 下载失败（{error}）") from error

    # Keep only one worker batch in flight. The exact canvas clips edge padding.
    slots = ((left, top) for top in range(0, height, TILE_SIZE)
             for left in range(0, width, TILE_SIZE))
    pending = {}
    for _ in range(args.workers):
        slot = next(slots, None)
        if slot is None:
            break
        pending[pool.submit(download_tile, *slot)] = slot
    try:
        while pending:
            finished, _ = wait(pending, return_when=FIRST_COMPLETED)
            for task in finished:
                slot = pending.pop(task)
                with task.result() as tile:
                    canvas.paste(tile, slot)
                next_slot = next(slots, None)
                if next_slot is not None:
                    pending[pool.submit(download_tile, *next_slot)] = next_slot
        return canvas
    except (ValueError, KeyboardInterrupt):
        for task in pending:
            task.cancel()
        wait(pending)
        canvas.close()
        raise


def save_jpeg(image, destination, quality):
    width, height = image.size
    xmp = f'''<x:xmpmeta xmlns:x="adobe:ns:meta/">
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
<rdf:Description rdf:about="" xmlns:GPano="http://ns.google.com/photos/1.0/panorama/"
 GPano:FullPanoWidthPixels="{width}" GPano:FullPanoHeightPixels="{height}"
 GPano:CroppedAreaImageWidthPixels="{width}" GPano:CroppedAreaImageHeightPixels="{height}"
 GPano:CroppedAreaLeftPixels="0" GPano:CroppedAreaTopPixels="0"
 GPano:ProjectionType="equirectangular" GPano:UsePanoramaViewer="True"/>
</rdf:RDF></x:xmpmeta>'''.encode("utf-8")
    with NamedTemporaryFile(dir=destination.parent, suffix=".tmp", delete=False) as output:
        temporary = Path(output.name)
    try:
        image.save(temporary, format="JPEG", quality=quality, xmp=xmp)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)


def download_panorama(image_api, opener, pool, panoid, args, row):
    meta_url = (os.getenv("PANOON_PHOTO_META_URL_TEMPLATE") or PHOTO_META_URL).format(panoid=panoid)
    body = fetch(opener, meta_url, args.timeout_secs, args.metadata_retries)
    size, metadata = panorama_metadata(body, args.zoom, args.resize)
    row.update(metadata)
    filename = "{lat},{lon}_{year}-{month}_{panoid}_d{heading}_z{zoom}.jpg".format_map(row)
    destination = args.output / filename
    if destination.exists() and not args.overwrite:
        with image_api.open(destination) as image:
            if image.format != "JPEG":
                raise ValueError(f"已有文件 {filename} 不是 JPEG")
            width, height = image.size
        row.update(status="exists", width=width, height=height, filename=filename)
        return

    template = os.getenv("PANOON_TILE_URL_TEMPLATE") or TILE_URL
    with stitch_panorama(image_api, opener, pool, template, panoid, metadata["zoom"], size, args) as canvas:
        if args.resize and args.resize != canvas.size:
            with canvas.resize(args.resize, image_api.Resampling.LANCZOS) as resized:
                save_jpeg(resized, destination, args.jpeg_quality)
        else:
            save_jpeg(canvas, destination, args.jpeg_quality)
    width, height = args.resize or size
    row.update(status="success", width=width, height=height, filename=filename)


def parse_resize(value):
    if value.lower() == "none":
        return None
    dimensions = re.fullmatch(r"([1-9][0-9]*)x([1-9][0-9]*)", value.lower())
    if not dimensions:
        raise argparse.ArgumentTypeError("请使用 WIDTHxHEIGHT 或 none")
    return tuple(map(int, dimensions.groups()))


def main():
    parser = argparse.ArgumentParser(description="按 PanoID 下载并拼接 Google Street View 全景 JPEG")
    parser.add_argument("panoids", nargs="*", metavar="PANOID", help="可直接传入一个或多个 PanoID")
    parser.add_argument("-i", "--input", action="append", type=Path, default=[], help="TXT、CSV 或 JSON，可重复指定")
    parser.add_argument("-o", "--output", required=True, type=Path, help="影像和本次运行清单的输出目录")
    parser.add_argument("--zoom", default="3", help="瓦片级别，默认 3，也可用 auto")
    parser.add_argument("--resize", type=parse_resize, default="2048x1024", help="默认 2048x1024，none 保留原尺寸")
    parser.add_argument("--workers", type=int, default=8, help="同时下载的瓦片数，默认 8")
    parser.add_argument("--jpeg-quality", type=int, default=95)
    parser.add_argument("--metadata-retries", type=int, default=6, help="元数据总尝试次数，默认 6")
    parser.add_argument("--tile-retries", type=int, default=4, help="每片瓦片总尝试次数，默认 4")
    parser.add_argument("--timeout-secs", type=int, default=20)
    parser.add_argument("--proxy-port", type=int, help="本地 HTTP 代理端口，默认读取系统代理设置")
    parser.add_argument("--overwrite", action="store_true", help="覆盖同名全景 JPEG")
    args = parser.parse_args()
    if args.zoom != "auto":
        if not re.fullmatch(r"[0-9]{1,3}", args.zoom) or int(args.zoom) > 255:
            parser.error("--zoom 需要 0 至 255 的整数或 auto")
        args.zoom = int(args.zoom)
    if not 1 <= args.workers <= 32 or not 50 <= args.jpeg_quality <= 100:
        parser.error("--workers 需要 1 至 32，--jpeg-quality 需要 50 至 100")
    if min(args.metadata_retries, args.tile_retries, args.timeout_secs) < 1:
        parser.error("尝试次数和超时必须大于 0")
    proxy = None
    if args.proxy_port is not None:
        if not 1 <= args.proxy_port <= 65535:
            parser.error("--proxy-port 需要 1 至 65535")
        proxy_url = f"http://127.0.0.1:{args.proxy_port}"
        proxy = {"http": proxy_url, "https": proxy_url}
    try:
        panoids = collect_panoids(args.panoids, args.input)
    except (OSError, ValueError, csv.Error) as error:
        parser.error(str(error))
    if not panoids:
        parser.error("请提供 PanoID 或 --input 文件")
    try:
        from PIL import Image
    except ImportError:
        parser.error("请先运行 python3 -m pip install 'Pillow>=11'")

    opener = build_opener(ProxyHandler(proxy))
    args.output.mkdir(parents=True, exist_ok=True)
    manifest_path = args.output / "gsv_download_manifest.csv"
    failed_path = args.output / "gsv_failed_panoids.txt"
    failure_count = 0
    with (manifest_path.open("w", encoding="utf-8", newline="") as manifest,
          failed_path.open("w", encoding="utf-8") as failed,
          ThreadPoolExecutor(max_workers=args.workers) as pool):
        writer = csv.DictWriter(manifest, fieldnames=MANIFEST_FIELDS)
        writer.writeheader()
        for index, panoid in enumerate(panoids, start=1):
            row = {"panoid": panoid}
            try:
                download_panorama(Image, opener, pool, panoid, args, row)
            except (OSError, HTTPException, ValueError, Image.DecompressionBombError) as error:
                row.update(status="failed", error=str(error))
                failure_count += 1
                failed.write(panoid + "\n")
                failed.flush()
            writer.writerow(row)
            manifest.flush()
            print(f"[{index}/{len(panoids)}] {row['status']} {panoid} {row.get('error', '')}".rstrip(), flush=True)
    return int(failure_count > 0)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except OSError as error:
        sys.exit(str(error))
