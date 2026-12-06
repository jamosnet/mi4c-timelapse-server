#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Photo viewer for /opt/battery-gatus/capt/
Run: python3 photo_viewer_v1.py
Optional: python3 photo_viewer_v1.py --count 8 --port 8082
"""

# Version log:
# v1 | 2026-12-02 | Initial version: show the newest N photos with previous/next
#                  navigation and a refresh button; use only Python standard library.

import argparse
import json
import mimetypes
import os
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote, urlparse, parse_qs

DEFAULT_DIRECTORY = "/opt/battery-gatus/capt"
DEFAULT_COUNT = 15
DEFAULT_PORT = 8083
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}


PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>照片查看器</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#171717;color:#eee;font-family:Arial,"Microsoft YaHei",sans-serif}
header{display:flex;align-items:center;justify-content:center;gap:12px;padding:14px;flex-wrap:wrap}
button{border:0;border-radius:7px;padding:10px 18px;font-size:16px;cursor:pointer;background:#3478d4;color:white}
button:disabled{opacity:.35;cursor:default}
#status{color:#bbb;font-size:14px}
main{height:calc(100vh - 68px);display:flex;align-items:center;justify-content:center;gap:12px;padding:10px}
#photo-wrap{height:100%;width: min( calc(100% - 110px), 1400px);display:flex;align-items:center;justify-content:center}
#photo{max-width:100%;max-height:100%;object-fit:contain}
.arrow{font-size:28px;padding:14px 18px}
#empty{color:#aaa;text-align:center}
@media(max-width:600px){main{gap:4px;padding:4px}.arrow{padding:10px;font-size:22px}#photo-wrap{width:calc(100% - 76px)}}
</style>
</head>
<body>
<header>
  <button id="refresh">刷新最新照片</button>
  <span id="status">正在加载…</span>
</header>
<main>
  <button class="arrow" id="prev" aria-label="上一张">‹</button>
  <div id="photo-wrap"><div id="empty">正在读取照片…</div></div>
  <button class="arrow" id="next" aria-label="下一张">›</button>
</main>
<script>
let photos = [], index = 0;
const wrap = document.getElementById('photo-wrap');
const statusText = document.getElementById('status');
const prev = document.getElementById('prev');
const next = document.getElementById('next');

function render() {
  wrap.innerHTML = '';
  if (!photos.length) {
    const empty = document.createElement('div');
    empty.id = 'empty';
    empty.textContent = '目录中没有找到照片';
    wrap.appendChild(empty);
    statusText.textContent = '0 张照片';
    prev.disabled = next.disabled = true;
    return;
  }
  index = Math.max(0, Math.min(index, photos.length - 1));
  const img = document.createElement('img');
  img.id = 'photo';
  img.alt = photos[index].name;
  img.src = photos[index].url;
  wrap.appendChild(img);
  statusText.textContent = `${index + 1} / ${photos.length}　${photos[index].name}`;
  prev.disabled = index === 0;
  next.disabled = index === photos.length - 1;
}

async function refreshPhotos() {
  const button = document.getElementById('refresh');
  button.disabled = true;
  statusText.textContent = '正在获取最新照片…';
  try {
    const response = await fetch('/api/images?_=' + Date.now(), {cache: 'no-store'});
    if (!response.ok) throw new Error('HTTP ' + response.status);
    const data = await response.json();
    photos = data.images;
    index = 0;
    render();
  } catch (e) {
    statusText.textContent = '加载失败：' + e.message;
  } finally {
    button.disabled = false;
  }
}

prev.addEventListener('click', () => { if (index > 0) { index--; render(); } });
next.addEventListener('click', () => { if (index < photos.length - 1) { index++; render(); } });
document.getElementById('refresh').addEventListener('click', refreshPhotos);
document.addEventListener('keydown', e => {
  if (e.key === 'ArrowLeft' && index > 0) { index--; render(); }
  if (e.key === 'ArrowRight' && index < photos.length - 1) { index++; render(); }
});
refreshPhotos();
</script>
</body>
</html>
"""


def main():
    parser = argparse.ArgumentParser(description="浏览目录中最新的照片")
    parser.add_argument("--directory", default=DEFAULT_DIRECTORY, help="照片目录")
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT, help="显示最新照片数量")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="HTTP 端口")
    args = parser.parse_args()

    directory = Path(args.directory).resolve()
    if not directory.is_dir():
        raise SystemExit("照片目录不存在或不是目录: {}".format(directory))
    if args.count < 1:
        raise SystemExit("--count 必须大于 0")

    class Handler(BaseHTTPRequestHandler):
        def send_bytes(self, status, content_type, body):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            parsed = urlparse(self.path)

            if parsed.path == "/":
                self.send_bytes(200, "text/html; charset=utf-8", PAGE.encode("utf-8"))
                return

            if parsed.path == "/api/images":
                try:
                    files = [
                        p for p in directory.iterdir()
                        if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
                    ]
                    # 按文件修改时间从新到旧；同一时间按文件名倒序。
                    files.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
                    selected = files[:args.count]
                    images = [
                        {
                            "name": p.name,
                            "url": "/images/" + quote(p.name) + "?v=" + str(p.stat().st_mtime_ns)
                        }
                        for p in selected
                    ]
                    body = json.dumps(
                        {"count": args.count, "total_found": len(files), "images": images},
                        ensure_ascii=False
                    ).encode("utf-8")
                    self.send_bytes(200, "application/json; charset=utf-8", body)
                except OSError as exc:
                    self.send_bytes(500, "text/plain; charset=utf-8", str(exc).encode("utf-8"))
                return

            if parsed.path.startswith("/images/"):
                filename = unquote(parsed.path[len("/images/"):])
                # 只允许访问照片目录的直接子文件，防止路径穿越。
                if not filename or filename in (".", "..") or "/" in filename or "\\" in filename:
                    self.send_error(404)
                    return
                target = (directory / filename).resolve()
                if target.parent != directory or not target.is_file() or target.suffix.lower() not in IMAGE_EXTENSIONS:
                    self.send_error(404)
                    return
                try:
                    content = target.read_bytes()
                    content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                    self.send_bytes(200, content_type, content)
                except OSError:
                    self.send_error(404)
                return

            self.send_error(404)

        def log_message(self, fmt, *args):
            print("[{}] {}".format(self.log_date_time_string(), fmt % args))

    server = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    print("照片目录: {}".format(directory))
    print("每次显示最新: {} 张".format(args.count))
    print("访问地址: http://<设备IP>:{}".format(args.port))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在停止服务…")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
