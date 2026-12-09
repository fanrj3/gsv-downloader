# gsv-downloader

从 PanoOne 提取的 Google Street View 全景搜索和下载脚本。按经纬度搜索 PanoID，再下载瓦片并拼接成带 GPano 元数据的 JPEG。

需要 Python 3.10 或更新版本。以下命令在仓库根目录运行。

## 搜索 PanoID

按中心点搜索时，`--point` 依次接收纬度和经度，`--radius` 的单位是米，默认 50 米。结果由近到远排列。

```bash
python3 search-panoids.py --point 37.8080 -122.4177 --radius 100 -o panoids.txt
```

也可以用 `--bbox WEST SOUTH EAST NORTH` 搜索经纬度边界框。向西和向南为负数。跨越 180° 经线时，西边界的经度大于东边界的经度。

```bash
python3 search-panoids.py --bbox -122.420 37.807 -122.416 37.810 -o panoids.txt
```

搜索脚本只使用 Python 标准库，通过 Google Maps 的街景覆盖瓦片查找当前公开街景。输出去重后每行一个 PanoID。省略 `-o` 时输出到终端。可以用 `--proxy-port 7897` 指定本地 HTTP 代理。

## 下载全景

```bash
python3 -m pip install -r requirements.txt
python3 download-gsv.py -i panoids.txt -o ./gsv-images
```

TXT 文件每行一个 PanoID。也可以直接传入一个或多个 ID，或者通过 `-i` 读取 CSV、JSON 和 PanoOne 导出的 `google-result.json`。CSV 识别 `panoid`、`pano_id`、`panoId` 和 `id` 列。

默认使用 zoom 3 并输出 2048 × 1024。使用 `--zoom auto --resize none` 下载最高可用分辨率，使用 `--proxy-port 7897` 指定本地 HTTP 代理。脚本默认跳过同名 JPEG，可以用 `--overwrite` 重新下载。

输出目录中的 `gsv_download_manifest.csv` 和 `gsv_failed_panoids.txt` 记录本次运行的结果。可以把失败列表作为下一次运行的输入。

```bash
python3 download-gsv.py -i ./gsv-images/gsv_failed_panoids.txt -o ./gsv-images
```

运行 `python3 download-gsv.py --help` 查看全部选项。
