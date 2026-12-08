#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Photo viewer for timelapse captures (default: /dev/shm/capt_batch)
Run:   python3 photo_viewer_8083.py
Opts:  python3 photo_viewer_8083.py --directory /dev/shm/capt_batch --port 8083 --count 30

Version log:
v1 | 2026-12-02 | Initial: newest N photos, prev/next + refresh; stdlib only.
v2 | 2026-12-08 | UI overhaul: thumbnail gallery grid (PIL, cached in /dev/shm)
                 + fullscreen viewer with touch swipe / tap zones / keyboard,
                 auto-refresh with "new photos" toast, capture time parsed from
                 filename (YYYYMMDD_HHMMSS), polished dark theme.
                 Stdlib only still; PIL optional (falls back to full images).
"""

import argparse
import json
import mimetypes
import os
import re
import time
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote, urlparse

DEFAULT_DIRECTORY = "/dev/shm/capt_batch"
DEFAULT_COUNT = 30
DEFAULT_PORT = 8083
DEFAULT_THUMB = 320
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
NAME_TIME_RE = re.compile(r"(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})")

try:
    from PIL import Image
    HAS_PIL = True
except ImportError:
    HAS_PIL = False


PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<link rel="icon" href="data:,">
<title>延时快照</title>
<style>
:root{
  --bg:#0e1116; --panel:#161b23; --card:#1d2430; --line:#2a3342;
  --txt:#e8ecf2; --dim:#8b96a8; --acc:#4f8ef7; --acc2:#69d2a0;
}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{margin:0;background:var(--bg);color:var(--txt);
  font-family:system-ui,-apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
button{font-family:inherit;border:0;border-radius:9px;padding:8px 14px;font-size:14px;
  cursor:pointer;background:var(--card);color:var(--txt);transition:background .15s,opacity .15s}
button:hover{background:#263042}
button:disabled{opacity:.35;cursor:default}
.btn-acc{background:var(--acc);color:#fff}
.btn-acc:hover{background:#3f7fe6}
.btn-on{background:#1d3a2b;color:var(--acc2);box-shadow:inset 0 0 0 1px #2c5c44}

header{position:sticky;top:0;z-index:20;display:flex;align-items:center;gap:10px;
  padding:10px 14px;background:rgba(14,17,22,.82);backdrop-filter:blur(10px);
  border-bottom:1px solid var(--line);flex-wrap:wrap}
header h1{font-size:16px;margin:0;font-weight:600;letter-spacing:.5px}
header h1 .dot{color:var(--acc2)}
#stats{color:var(--dim);font-size:13px;margin-right:auto}
#toast{position:fixed;top:60px;left:50%;transform:translateX(-50%) translateY(-8px);
  background:var(--acc2);color:#08281c;font-size:13px;font-weight:600;padding:7px 16px;
  border-radius:99px;opacity:0;pointer-events:none;transition:all .3s;z-index:50}
#toast.show{opacity:1;transform:translateX(-50%) translateY(0)}

#grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));
  gap:12px;padding:16px;max-width:1680px;margin:0 auto}
@media(max-width:520px){#grid{grid-template-columns:repeat(2,1fr);gap:8px;padding:8px}}
.card{position:relative;border-radius:12px;overflow:hidden;background:var(--card);
  cursor:pointer;aspect-ratio:4/3;border:1px solid var(--line)}
.card img{width:100%;height:100%;object-fit:cover;display:block;transition:transform .2s}
.card:hover img{transform:scale(1.05)}
.card .cap{position:absolute;left:0;right:0;bottom:0;padding:20px 10px 7px;font-size:12px;
  color:#dfe6ee;background:linear-gradient(transparent,rgba(5,8,12,.88));
  white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.card:first-child .cap::after{content:"　最新";color:var(--acc2);font-weight:700}
#empty{grid-column:1/-1;text-align:center;color:var(--dim);padding:80px 20px;font-size:15px}

#viewer{position:fixed;inset:0;z-index:30;background:#05070a;display:none;
  flex-direction:column}
#viewer.open{display:flex}
#vbar{display:flex;align-items:center;gap:10px;padding:10px 12px;flex-wrap:wrap;
  background:rgba(10,13,18,.9);border-bottom:1px solid var(--line)}
#vinfo{color:var(--dim);font-size:12px;margin-right:auto;min-width:0;line-height:1.45}
#vinfo b{color:var(--txt);font-weight:600;font-size:14px}
#vstage{flex:1;display:flex;align-items:center;justify-content:center;position:relative;
  overflow:hidden;touch-action:pan-y}
#vimg{max-width:100%;max-height:100%;object-fit:contain;user-select:none;
  -webkit-user-drag:none}
#vimg.loading{opacity:.4}
.nav{position:absolute;top:50%;transform:translateY(-50%);font-size:26px;
  padding:16px 12px;border-radius:12px;background:rgba(22,27,35,.72);z-index:5}
.nav:disabled{opacity:.2}
#prevB{left:10px} #nextB{right:10px}
.spin{position:absolute;width:34px;height:34px;border:3px solid #2a3342;
  border-top-color:var(--acc);border-radius:50%;animation:sp 1s linear infinite;display:none}
#vstage.waiting .spin{display:block}
@keyframes sp{to{transform:rotate(360deg)}}
</style>
</head>
<body>
<header>
  <h1><span class="dot">●</span> 延时快照</h1>
  <span id="stats">加载中…</span>
  <button id="autoBtn" title="每 10 秒自动检查新照片，最长连跑 60 分钟">自动刷新：关</button>
  <button id="refreshBtn" class="btn-acc">刷新</button>
</header>
<div id="grid"><div id="empty">正在读取照片…</div></div>
<div id="viewer">
  <div id="vbar">
    <span id="vinfo"></span>
    <button id="gridBtn">返回画廊</button>
    <button id="closeBtn" class="btn-acc">关闭 ✕</button>
  </div>
  <div id="vstage">
    <img id="vimg" alt="">
    <div class="spin"></div>
    <button class="nav" id="prevB">‹</button>
    <button class="nav" id="nextB">›</button>
  </div>
</div>
<div id="toast"></div>
<script>
let photos=[], idx=0, lastNewest=null, swipeX=null;
const $=id=>document.getElementById(id);
const grid=$('grid'), vimg=$('vimg'), vstage=$('vstage');

function capTime(name){
  const m=name.match(/(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})/);
  return m?`${m[1]}-${m[2]}-${m[3]} ${m[4]}:${m[5]}:${m[6]}`:name;
}
function toast(msg){
  const t=$('toast'); t.textContent=msg; t.classList.add('show');
  clearTimeout(t._h); t._h=setTimeout(()=>t.classList.remove('show'),2600);
}
function renderGrid(){
  grid.innerHTML='';
  if(!photos.length){
    grid.innerHTML='<div id="empty">目录中还没有照片，等下一轮抓拍吧</div>';
    $('stats').textContent='0 张照片'; return;
  }
  photos.forEach((p,i)=>{
    const c=document.createElement('div'); c.className='card';
    const img=document.createElement('img'); img.loading='lazy';
    img.src=p.thumb||p.url; img.alt=p.name;
    const cap=document.createElement('div'); cap.className='cap';
    cap.textContent=capTime(p.name);
    c.append(img,cap); c.onclick=()=>openViewer(i);
    grid.appendChild(c);
  });
  $('stats').textContent=`${photos.length} 张 · 最新 ${capTime(photos[0].name)}`;
}
function renderViewer(){
  if(!photos.length) return;
  idx=Math.max(0,Math.min(idx,photos.length-1));
  const p=photos[idx];
  vstage.classList.add('waiting'); vimg.classList.add('loading');
  vimg.onload=()=>{vstage.classList.remove('waiting');vimg.classList.remove('loading')};
  vimg.src=p.url; vimg.alt=p.name;
  $('vinfo').innerHTML=`<b>${idx+1} / ${photos.length}</b><br>${capTime(p.name)}`;
  $('prevB').disabled=idx===0; $('nextB').disabled=idx===photos.length-1;
}
function openViewer(i){idx=i;$('viewer').classList.add('open');renderViewer();
  history.pushState({v:1},'');}
function closeViewer(){$('viewer').classList.remove('open');vimg.src='';}
function step(d){const n=idx+d; if(n>=0&&n<photos.length){idx=n;renderViewer();}}

async function refresh(silent){
  try{
    const r=await fetch('/api/images?_='+Date.now(),{cache:'no-store'});
    if(!r.ok) throw new Error('HTTP '+r.status);
    const data=await r.json();
    const oldFirst=lastNewest; lastNewest=data.images.length?data.images[0].name:null;
    // 查看器打开时按名字保持当前位置
    const cur=photos[idx]?photos[idx].name:null;
    photos=data.images;
    if(cur){const j=photos.findIndex(p=>p.name===cur); idx=j>=0?j:0;}
    else idx=0;
    renderGrid();
    if($('viewer').classList.contains('open')) renderViewer();
    if(silent&&oldFirst&&lastNewest&&oldFirst!==lastNewest){
      const n=photos.findIndex(p=>p.name===oldFirst);
      toast(n<0?'已刷新':'有 '+n+' 张新照片');
    }
  }catch(e){ if(!silent) $('stats').textContent='加载失败：'+e.message; }
}
$('refreshBtn').onclick=()=>{toast('已刷新');refresh(false);};
// 自动刷新：10 秒一轮（配合最快 10s 的抓拍节奏），最长连跑 60 分钟后自动停止
const AUTO_MS=10000, AUTO_STOP_MS=60*60*1000;
let autoTimer=null, autoStopAt=0, nextAt=0;
function drawAuto(){
  const leftS=Math.max(0,Math.ceil((nextAt-Date.now())/1000));
  const totalS=Math.max(0,Math.ceil((autoStopAt-Date.now())/1000));
  $('autoBtn').textContent=`自动 ${leftS}s · 剩 ${Math.floor(totalS/60)} 分`;
}
$('autoBtn').onclick=function(){
  if(autoTimer){clearInterval(autoTimer);autoTimer=null;
    this.textContent='自动刷新：关';this.classList.remove('btn-on');return;}
  autoStopAt=Date.now()+AUTO_STOP_MS;
  nextAt=Date.now()+AUTO_MS;
  this.classList.add('btn-on');
  autoTimer=setInterval(()=>{
    const now=Date.now();
    if(now>=autoStopAt){
      clearInterval(autoTimer);autoTimer=null;
      this.textContent='自动刷新：关';this.classList.remove('btn-on');
      toast('自动刷新已连跑 60 分钟，自动停止');return;
    }
    if(now>=nextAt){nextAt=now+AUTO_MS;refresh(true);}
    drawAuto();
  },1000);
  drawAuto();
  toast('每 10 秒检查新照片，60 分钟后自动停止');
};
$('prevB').onclick=()=>step(-1);
$('nextB').onclick=()=>step(1);
$('closeBtn').onclick=closeViewer;
$('gridBtn').onclick=closeViewer;
document.addEventListener('keydown',e=>{
  if(!$('viewer').classList.contains('open')) return;
  if(e.key==='ArrowLeft')step(-1);
  if(e.key==='ArrowRight')step(1);
  if(e.key==='Escape')closeViewer();
});
vstage.addEventListener('touchstart',e=>{swipeX=e.touches[0].clientX;},{passive:true});
vstage.addEventListener('touchend',e=>{
  if(swipeX===null)return;
  const dx=e.changedTouches[0].clientX-swipeX; swipeX=null;
  if(Math.abs(dx)>48){ dx<0?step(1):step(-1); }
},{passive:true});
window.addEventListener('popstate',()=>{ if($('viewer').classList.contains('open')) closeViewer(); });
refresh(false);
</script>
</body>
</html>
"""


def make_thumb(src: Path, dst: Path, size: int) -> bool:
    """生成缩略图；失败返回 False（前端回退到原图）。"""
    try:
        with Image.open(src) as im:
            im.thumbnail((size, size), Image.LANCZOS)
            if im.mode not in ("RGB", "L"):
                im = im.convert("RGB")
            im.save(dst, "JPEG", quality=72)
        return True
    except Exception:
        return False


def evict_thumbs(thumb_dir: Path, keep: int = 300):
    """缩略图缓存淘汰：超过 keep 张时删除最旧的。"""
    try:
        files = [p for p in thumb_dir.iterdir() if p.is_file()]
        if len(files) <= keep:
            return
        files.sort(key=lambda p: p.stat().st_mtime)
        for p in files[: len(files) - keep]:
            p.unlink(missing_ok=True)
    except OSError:
        pass


def main():
    parser = argparse.ArgumentParser(description="延时摄影快照查看器（画廊版）")
    parser.add_argument("--directory", default=DEFAULT_DIRECTORY, help="照片目录")
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT, help="显示最新照片数量")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="HTTP 端口")
    parser.add_argument("--thumb-size", type=int, default=DEFAULT_THUMB, help="缩略图最长边像素")
    parser.add_argument(
        "--thumb-dir", default="/dev/shm/photo_thumbs",
        help="缩略图缓存目录（建议放 tmpfs，避免磨损闪存）",
    )
    args = parser.parse_args()

    directory = Path(args.directory).resolve()
    if not directory.is_dir():
        raise SystemExit("照片目录不存在或不是目录: {}".format(directory))
    if args.count < 1:
        raise SystemExit("--count 必须大于 0")

    thumb_dir = Path(args.thumb_dir)
    if HAS_PIL:
        try:
            thumb_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

    class Handler(BaseHTTPRequestHandler):
        def send_bytes(self, status, content_type, body):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _safe_name(self, raw):
            """只允许照片目录的直接子文件名，防路径穿越。"""
            name = unquote(raw)
            if not name or name in (".", "..") or "/" in name or "\\" in name:
                return None
            target = (directory / name).resolve()
            if target.parent != directory or not target.is_file():
                return None
            if target.suffix.lower() not in IMAGE_EXTENSIONS:
                return None
            return target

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
                    # 按修改时间从新到旧；同一时刻按文件名倒序。
                    files.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
                    selected = files[: args.count]
                    images = []
                    for p in selected:
                        st = p.stat()
                        thumb = None
                        if HAS_PIL and thumb_dir.is_dir():
                            cache = thumb_dir / (p.stem + "_" + str(args.thumb_size) + ".jpg")
                            if not cache.is_file() or cache.stat().st_mtime_ns < st.st_mtime_ns:
                                if make_thumb(p, cache, args.thumb_size):
                                    evict_thumbs(thumb_dir)
                            if cache.is_file():
                                thumb = "/thumbs/" + quote(cache.name)
                        images.append({
                            "name": p.name,
                            "url": "/images/" + quote(p.name) + "?v=" + str(st.st_mtime_ns),
                            "thumb": thumb,
                            "mtime": int(st.st_mtime),
                            "size": st.st_size,
                        })
                    body = json.dumps(
                        {"count": args.count, "total_found": len(files),
                         "has_pil": HAS_PIL, "images": images},
                        ensure_ascii=False,
                    ).encode("utf-8")
                    self.send_bytes(200, "application/json; charset=utf-8", body)
                except OSError as exc:
                    self.send_bytes(500, "text/plain; charset=utf-8", str(exc).encode("utf-8"))
                return

            if parsed.path.startswith("/images/"):
                target = self._safe_name(parsed.path[len("/images/"):].split("?")[0])
                if target is None:
                    self.send_error(404)
                    return
                try:
                    content = target.read_bytes()
                    ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                    self.send_bytes(200, ctype, content)
                except OSError:
                    self.send_error(404)
                return

            if parsed.path.startswith("/thumbs/"):
                name = unquote(parsed.path[len("/thumbs/"):])
                cache = (thumb_dir / name).resolve()
                if (not thumb_dir.is_dir() or cache.parent != thumb_dir.resolve()
                        or not cache.is_file()):
                    self.send_error(404)
                    return
                try:
                    self.send_bytes(200, "image/jpeg", cache.read_bytes())
                except OSError:
                    self.send_error(404)
                return

            self.send_error(404)

        def log_message(self, fmt, *args):
            print("[{}] {}".format(self.log_date_time_string(), fmt % args))

    server = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    print("照片目录: {}".format(directory))
    print("显示最新: {} 张 | 缩略图: {} (PIL={})".format(
        args.count, thumb_dir if HAS_PIL else "不可用", HAS_PIL))
    print("访问地址: http://<设备IP>:{}".format(args.port))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在停止服务…")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
