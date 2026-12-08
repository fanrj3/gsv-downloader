# gsv-downloader

从 PanoOne 提取的 Google Street View 全景下载脚本。根据 PanoID 获取全景元数据，并发下载瓦片，拼接成带 GPano 元数据的 JPEG。

## 安装和运行

需要 Python 3.10 或更新版本。在仓库根目录运行下面的命令。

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
