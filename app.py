"""
云笙 YunSheng · 网易云专辑下载与管理
------------------------------
纯本地运行的 Web 工具：
  * 粘贴专辑链接 → 自动下载（封面 / 歌词 / 标签一并整理）
  * 内置专辑列表页与播放器，直接播放本地文件
  * 一键打开文件夹 / 打包 ZIP，方便拷走

启动： python app.py
依赖： requests；可选 mutagen（写标签）
"""
from __future__ import annotations

import io
import json
import mimetypes
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse, quote

from netease import (
    ApiError,
    NetEase,
    parse_album_id,
    parse_artist_id,
    parse_playlist_id,
)

try:
    from tagger import HAVE_MUTAGEN, tag_audio
except Exception:  # pragma: no cover
    HAVE_MUTAGEN = False

    def tag_audio(*a, **kw):
        return False


ROOT = os.path.dirname(os.path.abspath(__file__))
DEFAULT_LIB = os.path.join(ROOT, "library")
DATA = os.path.join(ROOT, "data")
STATIC = os.path.join(ROOT, "static")
CACHE = os.path.join(DATA, "cache")
for d in (DEFAULT_LIB, DATA, STATIC, CACHE):
    os.makedirs(d, exist_ok=True)

COOKIE_FILE = os.path.join(DATA, "cookies.json")
SETTINGS_FILE = os.path.join(DATA, "settings.json")
PLAYLISTS_FILE = os.path.join(DATA, "playlists.json")

CLIENT = NetEase(COOKIE_FILE)
API_LOCK = threading.RLock()
JOBS: dict[str, "Job"] = {}
JOBS_LOCK = threading.Lock()

QUALITY = {
    "128": 128000,
    "192": 192000,
    "320": 320000,
    "lossless": 999000,
}

# 音质检测的兜底样本。关键：必须同时包含「免费曲目」和「VIP 专享曲目」，
# 因为免费曲目对任何账号都能给 320K，只有 VIP 曲目才反映会员权益。
# fee 含义：0/8 = 免费或免费试听，1 = VIP 专享，4 = 付费专辑。
PROBE_SAMPLES = [
    {"id": "1330348068", "name": "起风了", "fee": 8, "storedBr": 0},
    {"id": "1440296728", "name": "爱的回归线", "fee": 0, "storedBr": 0},
    {"id": "1901371647", "name": "孤勇者", "fee": 1, "storedBr": 0},
    {"id": "65766", "name": "富士山下", "fee": 1, "storedBr": 0},
]
PROBE_LEVELS = ["standard", "higher", "exhigh", "lossless"]

AUDIO_EXT = {".mp3", ".flac", ".m4a", ".ape", ".wav", ".ogg", ".aac", ".wma"}

# 精简版 Linux（容器 / 最小安装）常常没有 /etc/mime.types，mimetypes 会把音频
# 判成 application/octet-stream，浏览器可能因此拒绝播放。这里显式登记一份。
for _ext, _mime in (
    (".mp3", "audio/mpeg"), (".flac", "audio/flac"), (".m4a", "audio/mp4"),
    (".aac", "audio/aac"), (".ogg", "audio/ogg"), (".wav", "audio/wav"),
    (".ape", "audio/x-ape"), (".wma", "audio/x-ms-wma"),
    (".lrc", "text/plain"), (".m3u8", "application/vnd.apple.mpegurl"),
    (".json", "application/json"), (".js", "text/javascript"),
    (".css", "text/css"), (".svg", "image/svg+xml"), (".webp", "image/webp"),
):
    mimetypes.add_type(_mime, _ext)


# ------------------------------------------------------------------ 工具函数
# 只拦真正会造成麻烦的字符：跨平台都禁 / 与 NUL，其余符号（: * ? " < > |）在
# Linux 上合法，但文件拷到 Windows 会炸，所以统一清掉，保证库可以跨盘搬运。
_BAD = re.compile(r'[\\/:*?"<>|\r\n\t\x00-\x1f]')
# POSIX 单个文件名上限 255 **字节**（不是字符）。中文 3 字节/字，90 字必然超，
# 留出「01 - 」前缀和扩展名的余量后按 180 字节截断。
_NAME_BYTES = 180


def _clip_bytes(s: str, limit: int = _NAME_BYTES) -> str:
    raw = s.encode("utf-8")
    if len(raw) <= limit:
        return s
    return raw[:limit].decode("utf-8", "ignore").rstrip()


def safe_name(text: str, fallback: str = "未命名", limit: int = 90) -> str:
    s = _BAD.sub(" ", str(text or "")).strip()
    s = re.sub(r"\s+", " ", s)
    s = s.strip(". ")
    if len(s) > limit:
        s = s[:limit].rstrip()
    if os.name != "nt":
        s = _clip_bytes(s)
    return s or fallback


def as_int(v, default: int = 1) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} GB"


PICK_DIR_SCRIPT = r"""
import sys

try:
    import tkinter as tk
    from tkinter import filedialog
except Exception:
    sys.stderr.write("NO_TK")
    raise SystemExit(3)

try:
    root = tk.Tk()
except Exception:
    sys.stderr.write("NO_DISPLAY")
    raise SystemExit(4)

root.withdraw()
try:
    root.attributes("-topmost", True)
except Exception:
    pass
start = sys.argv[1] if len(sys.argv) > 1 else None
try:
    path = filedialog.askdirectory(title="选择音乐库目录", initialdir=start or None)
finally:
    root.destroy()
sys.stdout.write(path or "")
"""

# pick_directory 的失败原因，供接口层给出可操作的提示
PICK_NO_TK = "no-tk"        # 没装 tkinter（Linux 上通常是缺 python3-tk）
PICK_NO_DISPLAY = "no-gui"  # 有 tkinter 但没有图形界面（纯 SSH / 容器）
LAST_PICK_ERROR = ""        # 最近一次 pick_directory 失败的原因


def pick_directory(start: str = "") -> str | None:
    """弹系统「选择文件夹」对话框。

    返回：选中的路径；取消返回空串；失败返回 None（原因见 LAST_PICK_ERROR）。
    """
    global LAST_PICK_ERROR
    LAST_PICK_ERROR = ""
    # Linux 无 DISPLAY 时干脆别启动子进程，省得等 300 秒超时
    if os.name != "nt" and not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        LAST_PICK_ERROR = PICK_NO_DISPLAY
        return None
    args = [sys.executable, "-c", PICK_DIR_SCRIPT, start or ""]
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = 0x08000000  # CREATE_NO_WINDOW，别闪黑框
    env = dict(os.environ)
    # 子进程按 UTF-8 输出，否则 LANG=C 的机器上中文路径会编码失败
    env.update(PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=300,
                           encoding="utf-8", errors="replace", env=env, **kw)
    except Exception:
        LAST_PICK_ERROR = PICK_NO_DISPLAY
        return None
    err = (r.stderr or "").strip()
    if "NO_TK" in err:
        LAST_PICK_ERROR = PICK_NO_TK
        return None
    if r.returncode not in (0,) or "NO_DISPLAY" in err:
        LAST_PICK_ERROR = PICK_NO_DISPLAY
        return None
    out = (r.stdout or "").strip()
    return out.splitlines()[-1].strip() if out else ""


def load_settings() -> dict:
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"quality": "320"}


def save_settings(s: dict):
    with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=2)


_WARNED_LIB = False


def lib_dir() -> str:
    """当前音乐库根目录。每次现读设置，改完路径立即生效。"""
    global _WARNED_LIB
    p = (load_settings().get("libraryDir") or "").strip()
    if not p:
        return DEFAULT_LIB
    # 从 Windows 迁移过来的设置里可能是 D:\Music\library。POSIX 会把它当成
    # 相对路径，在当前目录下造出一个名叫 "D:\Music\library" 的怪目录，所以直接忽略。
    if os.name != "nt" and re.match(r"^[A-Za-z]:[\\/]", p):
        if not _WARNED_LIB:
            _WARNED_LIB = True
            print(f"[提示] 设置里的音乐库路径 {p} 属于 Windows，本机不可用，"
                  f"暂用 {DEFAULT_LIB}，可在设置里重新选择。")
        return DEFAULT_LIB
    try:
        return os.path.normpath(os.path.abspath(os.path.expanduser(p)))
    except Exception:
        return DEFAULT_LIB


def ensure_lib() -> str:
    d = lib_dir()
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return d


def get_login() -> dict:
    with API_LOCK:
        try:
            st = CLIENT.login_status()
        except Exception as e:
            st = {"logged": False, "error": _err_text(e)}
    if not st.get("logged"):
        # 可能是网络失败，沿用已保存的用户信息
        if CLIENT.user:
            return {"logged": True, "user": CLIENT.user, "cached": True}
    return st


def cookie_facts(pairs: dict) -> str:
    """导入失败时给一句能自查的信息：收到了哪些键、MUSIC_U 多长。"""
    if not pairs:
        return "一个 Cookie 都没解析出来"
    mu = len(pairs.get("MUSIC_U") or "")
    names = ", ".join(sorted(pairs))
    if not mu:
        tip = "（没收到 MUSIC_U）"
    elif mu < 200:
        tip = f"（MUSIC_U 只有 {mu} 字符，正常在 600~900，估计没复制全）"
    else:
        tip = ""
    return f"收到 {len(pairs)} 个 Cookie：{names}，MUSIC_U {mu} 字符{tip}"


def artist_of(song: dict, album: dict | None = None) -> str:
    ars = song.get("ar") or song.get("artists") or []
    if ars:
        return " / ".join(a.get("name", "") for a in ars if a.get("name"))
    if album:
        return (album.get("artist") or {}).get("name", "")
    return "未知艺术家"


def cover_big(url: str, size: int = 1024) -> str:
    if not url:
        return ""
    base = url.split("?param=")[0]
    return f"{base}?param={size}y{size}"


# ------------------------------------------------------------------ 专辑/曲目构建
def library_index(aid) -> dict:
    """返回 {曲目id: 库内记录}，用于判断已下载。"""
    for a in scan_library():
        if str(a.get("id")) == str(aid):
            return {t["id"]: t for t in a["tracks"]}
    return {}


def album_info_from(album: dict, songs: list) -> dict:
    artists = [x.get("name") for x in (album.get("artists") or []) if x.get("name")]
    if not artists:
        artists = [(album.get("artist") or {}).get("name") or "未知艺术家"]
    pt = album.get("publishTime")
    year = time.strftime("%Y", time.localtime(pt / 1000)) if pt else ""
    return {
        "id": album.get("id"),
        "name": album.get("name"),
        "artist": " / ".join(artists),
        "artists": artists,
        "year": year,
        "company": album.get("company") or "",
        "description": album.get("description") or "",
        "cover": album.get("picUrl") or "",
        "publishTime": pt,
    }


def build_track_list(songs: list, album: dict, exist_map: dict,
                     only: list | None = None) -> list[dict]:
    out = []
    for i, s in enumerate(songs):
        sid = s.get("id")
        if only and str(sid) not in only:
            continue
        old = exist_map.get(sid) or {}
        out.append({
            "id": sid,
            "no": s.get("no") or i + 1,
            "disc": as_int(s.get("cd") or s.get("disc") or 1),
            "title": s.get("name") or "",
            "artist": artist_of(s, album),
            "duration": s.get("dt") or s.get("duration") or 0,
            "fee": s.get("fee"),
            "exists": bool(old),
            "file": old.get("file") or "",
            "size": old.get("size") or 0,
        })
    out.sort(key=lambda t: (t["disc"], t["no"]))
    return out


def playlist_groups(songs: list[dict]) -> tuple[list[dict], dict]:
    """把歌单曲目按专辑分组，返回 (专辑列表, {专辑id: {曲目id}})。

    歌单里的曲目本来就散落在各张专辑上，下载时按专辑归位，
    这样文件仍然落在 album/<专辑> 目录里，和其它下载方式保持一致。
    """
    groups: dict = {}
    order: list = []
    picks: dict = {}
    for s in songs:
        al = s.get("al") or {}
        aid = al.get("id")
        if not aid:
            continue  # 没有专辑归属（电台/私人漫游之类），跳过
        key = str(aid)
        if key not in groups:
            groups[key] = {
                "id": aid,
                "name": al.get("name") or "",
                "picUrl": al.get("picUrl") or "",
                "publishTime": al.get("publishTime"),
                "size": 0,
            }
            order.append(key)
            picks[key] = set()
        groups[key]["size"] += 1
        picks[key].add(str(s.get("id")))
    return [groups[k] for k in order], picks


# ------------------------------------------------------------------ 下载任务
class Job(threading.Thread):
    def __init__(self, album: dict, tracks: list[dict], quality: str, force: bool):
        super().__init__(daemon=True)
        self.cancelled = False
        self.on_progress = None
        self.id = uuid.uuid4().hex[:10]
        self.album = album
        self.tracks = tracks
        self.quality = quality if quality in QUALITY else "320"
        self.br = QUALITY[self.quality]
        self.force = force
        self.created = time.time()
        self.dir = ""
        self.status = "running"
        self.message = "准备中"
        self.lock = threading.Lock()
        self.file_lock = threading.Lock()
        self.items = []
        for t in tracks:
            self.items.append({
                "sid": t["id"],
                "title": t.get("title") or "",
                "state": "wait",
                "error": "",
                "size": 0,
                "file": "",
            })
        self.total = len(self.items)
        self.done = 0
        self.ok = 0
        self.fail = 0

    # ---- 快照 ----
    def snapshot(self) -> dict:
        with self.lock:
            return {
                "id": self.id,
                "albumId": self.album.get("id"),
                "albumName": self.album.get("name"),
                "artist": self.album.get("artist"),
                "cover": cover_big(self.album.get("cover", ""), 200),
                "status": self.status,
                "message": self.message,
                "total": self.total,
                "done": self.done,
                "ok": self.ok,
                "fail": self.fail,
                "dir": os.path.basename(self.dir) if self.dir else "",
                "quality": self.quality,
                "created": self.created,
                "items": list(self.items),
            }

    def cancel(self):
        self.cancelled = True

    def _set(self, sid: str, **kw):
        with self.lock:
            for it in self.items:
                if it["sid"] == sid:
                    it.update(kw)
                    break

    def _bump(self, success: bool, count_ok: bool = True):
        with self.lock:
            self.done += 1
            if success:
                if count_ok:
                    self.ok += 1
            else:
                self.fail += 1
            self.message = f"已完成 {self.done}/{self.total}"
        if self.on_progress:
            try:
                self.on_progress(self)
            except Exception:
                pass

    # ---- 主流程 ----
    def run(self):
        try:
            self._prepare_dir()
            workers = 3 if self.total >= 3 else 1
            with ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(self._one, self.tracks))
            self._finish()
            self.status = "done" if self.fail == 0 else "partial"
            self.message = (
                f"完成：{self.ok} 首" + (f"，{self.fail} 首失败" if self.fail else "")
            )
        except Exception as e:  # pragma: no cover
            self.status = "error"
            self.message = f"出错：{_err_text(e)}"

    def _prepare_dir(self):
        a = self.album
        arts = [x for x in (a.get("artists") or []) if x]
        artist = safe_name(arts[0] if arts else (a.get("artist") or "未知艺术家"))
        name = safe_name(a.get("name") or str(a.get("id")))
        d = os.path.join(lib_dir(), artist, name)
        meta_path = os.path.join(d, "album.json")
        if os.path.exists(meta_path):
            try:
                old = json.load(open(meta_path, encoding="utf-8"))
                if str(old.get("id")) != str(a.get("id")):
                    d = os.path.join(lib_dir(), artist, f"{name} ({a.get('id')})")
            except Exception:
                pass
        os.makedirs(d, exist_ok=True)
        self.dir = d

        # 封面
        cover_path = os.path.join(d, "cover.jpg")
        cur = self.album.get("cover", "")
        if cur and (not os.path.exists(cover_path) or os.path.getsize(cover_path) < 1024):
            try:
                r = _http_get(cover_big(cur, 1024), timeout=30)
                if r and r.status_code == 200 and len(r.content) > 1024:
                    with open(cover_path, "wb") as f:
                        f.write(r.content)
            except Exception:
                pass

    def _one(self, track: dict):
        sid = track["id"]
        title = track.get("title") or str(sid)
        if self.cancelled:
            self._set(sid, state="cancel")
            self._bump(True, count_ok=False)
            return
        if not self.force and track.get("exists") and track.get("file"):
            self._set(sid, state="skip", file=track["file"], size=track.get("size", 0))
            self._bump(True)
            return
        for attempt in range(3):
            self._set(sid, state="downloading", error="", size=0)
            try:
                self._download(track)
            except Unavailable as e:
                self._set(sid, state="fail", error=str(e))
                self._bump(False)
                return
            except Exception as e:
                # 网易云偶发空 body / 502 / 风控，隔一两秒重试往往就好了，
                # 不必让用户看到一串 JSONDecodeError。
                if attempt < 2 and _transient(e):
                    self._set(sid, state="downloading",
                             error=f"网络波动，正在重试（{attempt + 1}/2）")
                    time.sleep(1.2 * (attempt + 1))
                    continue
                self._set(sid, state="fail", error=_err_text(e))
                self._bump(False)
                return
            else:
                self._bump(True)
                return

    def _download(self, track: dict):
        sid = track["id"]
        with API_LOCK:
            info = CLIENT.song_url(sid, self.quality)
        url = info.get("url")
        if info.get("freeTrialInfo"):
            # 客户端通道对无权益账号会给 30 秒试听片段，不能当整首存下来
            raise Unavailable("只能试听该曲目（账号没有会员权益）")
        if not url:
            raise Unavailable(self._why(info))
        fmt = (info.get("type") or "").lower()
        ext = "." + fmt if fmt in ("mp3", "flac", "m4a", "ape", "wav", "ogg", "aac") else ".mp3"
        no = track.get("no") or 0
        base = f"{int(no):02d} - {safe_name(track.get('title'))}" if no else safe_name(track.get("title"))
        path = os.path.join(self.dir, base + ext)
        tmp = path + ".part"

        got = 0
        r = _http_get(url, stream=True, timeout=60)
        if not r or r.status_code not in (200, 206):
            raise RuntimeError(f"HTTP {(r.status_code if r else '连接失败')}")
        total = int(r.headers.get("Content-Length") or 0)
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(64 * 1024):
                if not chunk:
                    continue
                f.write(chunk)
                got += len(chunk)
                if total:
                    self._set(sid, state="downloading", size=got)
        r.close()
        if got < 1024:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise RuntimeError("下载内容过小，可能已失效")
        os.replace(tmp, path)

        # 歌词
        lyric_text, trans_text = "", ""
        with API_LOCK:
            ly = CLIENT.lyric(sid)
        lyric_text = ((ly.get("lrc") or {}).get("lyric") or "").strip()
        trans_text = ((ly.get("tlyric") or {}).get("lyric") or "").strip()
        lrc_name = ""
        if lyric_text:
            full = lyric_text
            if trans_text:
                full += "\n\n" + trans_text
            lrc_path = os.path.join(self.dir, base + ".lrc")
            try:
                with open(lrc_path, "w", encoding="utf-8") as f:
                    f.write(full)
                lrc_name = os.path.basename(lrc_path)
            except OSError:
                pass

        # 标签
        tag_audio(
            path,
            title=track.get("title") or "",
            artist=track.get("artist") or self.album.get("artist") or "",
            album=self.album.get("name") or "",
            album_artist=self.album.get("artist") or "",
            track_no=track.get("no"),
            disc_no=track.get("disc"),
            year=self.album.get("year") or "",
            cover_path=os.path.join(self.dir, "cover.jpg"),
            lyric=lyric_text,
        )

        self._set(sid, state="ok", file=os.path.basename(path),
                  size=got, br=info.get("br"), error="")
        with self.lock:
            for t in self.tracks:
                if t["id"] == sid:
                    t["file"] = os.path.basename(path)
                    t["lrc"] = lrc_name
                    t["exists"] = True
                    t["size"] = got
                    t["br"] = info.get("br")
                    break
        self._write_album_json()

    def _why(self, info: dict) -> str:
        code = info.get("code")
        fee = info.get("fee")
        if code == 404 or fee == 4:
            return "版权下架/无版权"
        if info.get("freeTrialInfo"):
            return "只能试听：账号没有该曲目的会员权益"
        if code in (403, -110):
            if not (CLIENT.user or {}).get("id"):
                return "需要登录（未登录只能下 128K 试听）"
            return "账号无此音质权限，请降低音质或确认会员状态"
        if info.get("msg"):
            return str(info["msg"])
        return "无可用播放地址"

    def _collect_tracks(self) -> list[dict]:
        """合并本次任务曲目与 album.json 里仍存在的曲目，避免部分下载覆盖记录。"""
        merged: dict = {}
        order: list = []
        mp = os.path.join(self.dir, "album.json")
        if os.path.exists(mp):
            try:
                with open(mp, "r", encoding="utf-8") as f:
                    old = json.load(f)
                for t in old.get("tracks") or []:
                    fn = unquote(t.get("file") or "")
                    if fn and os.path.exists(os.path.join(self.dir, fn)):
                        item = dict(t)
                        item["file"] = fn
                        merged[t.get("id")] = item
                        order.append(t.get("id"))
            except Exception:
                pass
        for t in self.tracks:
            fn = t.get("file") or ""
            if not fn:
                continue
            merged[t["id"]] = {
                "id": t["id"],
                "no": t.get("no"),
                "disc": as_int(t.get("disc") or 1),
                "title": t.get("title"),
                "artist": t.get("artist"),
                "duration": t.get("duration"),
                "file": fn,
                "lrc": t.get("lrc") or "",
                "br": t.get("br"),
                "size": t.get("size") or 0,
            }
            if t["id"] not in order:
                order.append(t["id"])
        out = [merged[i] for i in order if i in merged]
        out.sort(key=lambda x: (as_int(x.get("disc") or 1), x.get("no") or 0))
        return out

    def _write_album_json(self) -> list[dict]:
        if not self.dir:
            return []
        with self.file_lock:
            tracks = self._collect_tracks()
            a = self.album
            data = {
                "id": a.get("id"),
                "name": a.get("name"),
                "artist": a.get("artist"),
                "artists": a.get("artists") or [],
                "year": a.get("year") or "",
                "company": a.get("company") or "",
                "publishTime": a.get("publishTime"),
                "description": a.get("description") or "",
                "cover": "cover.jpg" if os.path.exists(os.path.join(self.dir, "cover.jpg")) else "",
                "source": f"https://music.163.com/#/album?id={a.get('id')}",
                "quality": self.quality,
                "downloadedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
                "tracks": tracks,
            }
            try:
                with open(os.path.join(self.dir, "album.json"), "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
            except OSError:
                pass
            return tracks

    def _finish(self):
        tracks = self._write_album_json()
        # m3u8 播放列表（UTF-8 BOM，兼容 Windows 播放器）
        try:
            lines = ["#EXTM3U"]
            for t in tracks:
                dur = int((t.get("duration") or 0) // 1000)
                lines.append(f"#EXTINF:{dur},{t.get('artist') or ''} - {t.get('title')}")
                lines.append(t["file"])
            if len(lines) > 1:
                with open(os.path.join(self.dir, "playlist.m3u8"), "w", encoding="utf-8-sig") as f:
                    f.write("\n".join(lines) + "\n")
        except OSError:
            pass


class BatchJob(threading.Thread):
    """按歌手批量下载：专辑串行，单张专辑内部 3 线程并发。"""

    def __init__(self, artist: dict, albums: list[dict], quality: str, force: bool,
                 picks: dict | None = None, kind: str = "batch"):
        super().__init__(daemon=True)
        self.id = uuid.uuid4().hex[:10]
        self.artist = artist
        self.albums = albums
        self.kind = kind          # batch = 歌手整站；playlist = 歌单（按专辑分组，只取勾选曲目）
        self.picks = picks or {}  # {专辑id: {曲目id, ...}}
        self.quality = quality if quality in QUALITY else "320"
        self.force = force
        self.created = time.time()
        self.status = "running"
        self.message = "准备中"
        self.cancelled = False
        self.lock = threading.Lock()
        self.done = 0
        self.ok = 0
        self.fail = 0
        self.items = [{
            "id": a.get("id"),
            "name": a.get("name") or "",
            "cover": cover_big(a.get("picUrl") or "", 120),
            "year": time.strftime("%Y", time.localtime(a["publishTime"] / 1000)) if a.get("publishTime") else "",
            "state": "wait",
            "done": 0,
            "total": as_int(a.get("size") or 0, 0),
            "ok": 0,
            "fail": 0,
            "error": "",
        } for a in albums]
        self._lib = {str(a.get("id")): {t["id"]: t for t in a["tracks"]} for a in scan_library()}

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "id": self.id,
                "type": "batch",
                "kind": self.kind,
                "albumId": None,
                "albumName": self.artist.get("name") or "歌手",
                "artist": self.artist.get("name") or "",
                "cover": self.artist.get("avatar") or "",
                "status": self.status,
                "message": self.message,
                "total": len(self.items),
                "done": self.done,
                "ok": self.ok,
                "fail": self.fail,
                "quality": self.quality,
                "created": self.created,
                "albums": [dict(x) for x in self.items],
            }

    def cancel(self):
        self.cancelled = True

    def _item(self, aid):
        for it in self.items:
            if str(it["id"]) == str(aid):
                return it
        return None

    def _set(self, aid, **kw):
        with self.lock:
            it = self._item(aid)
            if it:
                it.update(kw)

    def _on_progress(self, job):
        aid = job.album.get("id")
        self._set(aid, done=job.done, total=job.total, ok=job.ok, fail=job.fail)
        if self.cancelled:
            job.cancelled = True

    def run(self):
        total = len(self.albums)
        try:
            for idx, a in enumerate(self.albums):
                if self.cancelled:
                    break
                self._set(a["id"], state="running")
                self.message = f"正在下载 {a.get('name')}（{idx + 1}/{total}）"
                try:
                    d = None
                    for _try in range(3):
                        try:
                            with API_LOCK:
                                d = CLIENT.album(a["id"])
                            break
                        except Exception as e:
                            if _try >= 2 or not _transient(e):
                                raise
                            self.message = f"接口波动，{1 + _try}s 后重试「{a.get('name')}」"
                            time.sleep(1.2 * (_try + 1))
                    alb = d.get("album") or {}
                    songs = d.get("songs") or []
                    if not alb or not songs:
                        raise RuntimeError("专辑无曲目或已下架")
                    info = album_info_from(alb, songs)
                    tracks = build_track_list(songs, alb, self._lib.get(str(a["id"])) or {})
                    pick = self.picks.get(str(a["id"]))
                    if pick:
                        tracks = [t for t in tracks if str(t["id"]) in pick]
                    if not tracks:
                        raise RuntimeError("没有可下载的曲目")
                    job = Job(info, tracks, self.quality, self.force)
                    job.on_progress = self._on_progress
                    job.run()
                    errs = [f"{it['title']}：{it['error']}" for it in job.items if it["state"] == "fail"]
                    self._set(
                        a["id"],
                        state="done" if job.fail == 0 else "partial",
                        done=job.done, total=job.total, ok=job.ok, fail=job.fail,
                        error=("；".join(errs[:2]) if errs else ""),
                    )
                    self._lib[str(a["id"])] = {t["id"]: t for t in job.tracks if t.get("file")}
                except Exception as e:
                    self._set(a["id"], state="fail", error=_err_text(e))
                with self.lock:
                    self.done += 1
                    it = self._item(a["id"])
                    if it:
                        if it["state"] == "done":
                            self.ok += 1
                        elif it["state"] in ("fail", "partial"):
                            self.fail += 1
            if self.cancelled and self.done < total:
                self.status = "canceled"
                self.message = f"已停止（完成 {self.done}/{total} 张）"
                with self.lock:
                    for it in self.items:
                        if it["state"] in ("wait", "running"):
                            it["state"] = "cancel"
            else:
                self.status = "done" if self.fail == 0 else "partial"
                self.message = f"完成 {self.done} 张专辑" + (
                    f"，{self.fail} 张有问题" if self.fail else "")
        except Exception as e:
            self.status = "error"
            self.message = f"出错：{_err_text(e)}"


class Unavailable(Exception):
    pass


def _transient(e: BaseException) -> bool:
    """判断是不是「过一会儿再试就好」的错误。"""
    if isinstance(e, ApiError):
        return True
    if isinstance(e, RuntimeError) and "网络请求失败" in str(e):
        return True
    name = type(e).__name__
    return isinstance(e, OSError) or name in (
        "ConnectionError", "ReadTimeout", "ConnectTimeout", "Timeout",
        "ChunkedEncodingError", "JSONDecodeError", "ContentDecodingError",
    )


def _err_text(e: BaseException) -> str:
    """把异常翻成一句人能看懂的话，不把类名和调用栈甩到界面上。"""
    if isinstance(e, (ApiError, Unavailable)):
        return str(e)
    name = type(e).__name__
    if name in ("JSONDecodeError", "ContentDecodingError", "ChunkedEncodingError"):
        return "接口返回内容不完整（网络波动），已自动重试仍失败，请再试一次"
    if name in ("ConnectionError", "ReadTimeout", "ConnectTimeout", "Timeout"):
        return "网络连接超时，请检查网络后重试"
    if name in ("PermissionError", "OSError") and getattr(e, "errno", None) == 13:
        return "没有写入权限，请到设置里换一个音乐库目录"
    txt = str(e).strip()
    return f"{name}: {txt}" if txt else name


def _http_get(url, retries: int = 2, **kw):
    """带重试的 GET；最终失败抛出可读异常。"""
    import requests

    hdr = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Referer": "https://music.163.com/",
    }
    last = None
    for i in range(retries + 1):
        try:
            r = requests.get(url, headers=hdr, **kw)
            if r.status_code >= 500 and i < retries:
                r.close()
                time.sleep(0.6 * (i + 1))
                continue
            return r
        except Exception as e:
            last = e
            if i < retries:
                time.sleep(0.6 * (i + 1))
    raise RuntimeError(f"网络请求失败（已重试 {retries} 次）：{type(last).__name__}")


# ------------------------------------------------------------------ 音乐库
# 歌手名首字母：优先用 pypinyin（装了就更准），没装则用 GB2312 区位码近似。
# 一级汉字（区位 16-55 区）在 GB2312 里基本按拼音排列，落点可反推声母；
# 二级汉字按部首排序，反推不出拼音，直接归到 # 免得错进别的字母。
try:  # 可选依赖，缺了不影响运行
    from pypinyin import Style as _PinyinStyle
    from pypinyin import lazy_pinyin as _lazy_pinyin

    HAVE_PINYIN = True
except Exception:  # pragma: no cover
    HAVE_PINYIN = False

_ARTIST_BOUNDS = [
    (1601, "A"), (1637, "B"), (1833, "C"), (2078, "D"), (2274, "E"),
    (2302, "F"), (2433, "G"), (2594, "H"), (2787, "J"), (3106, "K"),
    (3212, "L"), (3472, "M"), (3635, "N"), (3722, "O"), (3730, "P"),
    (3858, "Q"), (4027, "R"), (4086, "S"), (4390, "T"), (4558, "W"),
    (4684, "X"), (4925, "Y"), (5249, "Z"),
]


def initial_of(text: str) -> str:
    """取名字首字符的字母分组：中文按拼音声母，英文按字母，其它归 #。"""
    s = str(text or "").strip()
    if not s:
        return "#"
    ch = s[0]
    if ch.isascii():
        return ch.upper() if ch.isalpha() else "#"

    if HAVE_PINYIN:
        try:
            py = _lazy_pinyin(ch, style=_PinyinStyle.FIRST_LETTER,
                              errors=lambda _x: ["#"])
            if py and py[0] and py[0][0].isascii() and py[0][0].isalpha():
                return py[0][0].upper()
        except Exception:
            pass

    try:
        raw = ch.encode("gb2312")
    except UnicodeEncodeError:
        return "#"  # 韩文、生僻字、emoji 等
    if len(raw) != 2:
        return "#"
    code = (raw[0] - 160) * 100 + (raw[1] - 160)
    if code > 5590:
        return "#"  # 二级汉字按部首排序，反推不可靠
    out = "#"
    for start, letter in _ARTIST_BOUNDS:
        if code >= start:
            out = letter
        else:
            break
    return out


def split_artists(album: dict) -> list[str]:
    """从专辑记录里取出歌手名数组，兼容 artists 数组与 'A / B' 字符串。"""
    names = album.get("artists")
    if not isinstance(names, list) or not names:
        names = str(album.get("artist") or "").split(" / ")
    out, seen = [], set()
    for n in names:
        n = str(n or "").strip()
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return out


def artist_index(albums: list[dict]) -> list[dict]:
    """歌手清单 + 各自的专辑数 + 分组字母，已按字母/名称排好序。"""
    counts: dict[str, int] = {}
    for a in albums:
        for n in split_artists(a):
            counts[n] = counts.get(n, 0) + 1
    rows = [
        {"name": n, "count": c, "initial": initial_of(n)}
        for n, c in counts.items()
    ]
    rows.sort(key=lambda r: (r["initial"] == "#", r["initial"], r["name"]))
    return rows


def scan_library() -> list[dict]:
    albums = []
    root = lib_dir()
    if not os.path.isdir(root):
        return albums
    for artist_dir in sorted(os.listdir(root)):
        ap = os.path.join(root, artist_dir)
        if not os.path.isdir(ap):
            continue
        for alb_dir in sorted(os.listdir(ap)):
            dp = os.path.join(ap, alb_dir)
            meta_path = os.path.join(dp, "album.json")
            if not os.path.isdir(dp) or not os.path.exists(meta_path):
                continue
            try:
                with open(meta_path, "r", encoding="utf-8") as f:
                    meta = json.load(f)
            except Exception:
                continue
            tracks = []
            total = 0
            for t in meta.get("tracks") or []:
                fn = unquote(t.get("file") or "")
                fp = os.path.join(dp, fn) if fn else ""
                if not fn or not os.path.exists(fp):
                    continue
                size = os.path.getsize(fp)
                total += size
                rel = "/".join([quote(artist_dir), quote(alb_dir), quote(fn)])
                tracks.append({
                    "id": t.get("id"),
                    "file": fn,
                    "title": t.get("title") or fn,
                    "artist": t.get("artist") or meta.get("artist") or "",
                    "no": t.get("no") or 0,
                    "disc": as_int(t.get("disc") or 1),
                    "duration": t.get("duration") or 0,
                    "size": size,
                    "url": "/media/" + rel,
                    "lrcUrl": ("/api/lyric?p=" + quote(f"/{artist_dir}/{alb_dir}/{t['lrc']}")) if t.get("lrc") else "",
                })
            if not tracks:
                continue
            cover_rel = "/".join([quote(artist_dir), quote(alb_dir), "cover.jpg"])
            has_cover = os.path.exists(os.path.join(dp, "cover.jpg"))
            albums.append({
                "dir": f"{artist_dir}/{alb_dir}",
                "id": meta.get("id"),
                "name": meta.get("name") or alb_dir,
                "artist": meta.get("artist") or artist_dir,
                "year": meta.get("year") or "",
                "company": meta.get("company") or "",
                "description": meta.get("description") or "",
                "count": len(tracks),
                "size": total,
                "sizeText": human_size(total),
                "quality": meta.get("quality") or "",
                "downloadedAt": meta.get("downloadedAt") or "",
                "cover": ("/media/" + cover_rel) if has_cover else "",
                "source": meta.get("source") or "",
                "tracks": tracks,
            })
    albums.sort(key=lambda a: a.get("downloadedAt") or "", reverse=True)
    return albums


# ------------------------------------------------------------------ 音质检测
def probe_samples_from_library(limit: int = 3) -> list[dict]:
    """
    从音乐库里挑几首「已经下过、码率已知」的曲目做样本。

    这比内置样本更有说服力：同一首歌你之前拿到 320K，现在再探测还是 320K，
    结论直接对得上，不会出现「检测说 128K、实际下到 320K」的矛盾。
    """
    root = lib_dir()
    if not os.path.isdir(root):
        return []
    cand: list[dict] = []
    for artist_dir in sorted(os.listdir(root)):
        ap = os.path.join(root, artist_dir)
        if not os.path.isdir(ap):
            continue
        for alb_dir in sorted(os.listdir(ap)):
            mp = os.path.join(ap, alb_dir, "album.json")
            if not os.path.exists(mp):
                continue
            try:
                with open(mp, "r", encoding="utf-8") as f:
                    meta = json.load(f)
            except Exception:
                continue
            for t in meta.get("tracks") or []:
                sid = str(t.get("id") or "").strip()
                if not sid:
                    continue
                cand.append({
                    "id": sid,
                    "name": t.get("title") or "",
                    "storedBr": as_int(t.get("br") or 0),
                })
            if len(cand) >= 40:
                break
        if len(cand) >= 40:
            break
    # 优先取已知高码率的：它们能证明「这个账号确实拿到过高码率」
    cand.sort(key=lambda x: -x["storedBr"])
    out, seen = [], set()
    for c in cand:
        if c["id"] in seen:
            continue
        seen.add(c["id"])
        out.append(c)
        if len(out) >= limit:
            break
    return out


def probe_one(sid: str) -> dict:
    """探测单曲。返回四档结果 + 该曲目自身的上限。"""
    try:
        levels = CLIENT.probe_quality(sid)
    except Exception as e:
        levels = {lv: {"ok": False, "br": 0, "error": _err_text(e)}
                  for lv in PROBE_LEVELS}
    best_lv, max_br, has_flac = "", 0, False
    for lv in PROBE_LEVELS:
        row = levels.get(lv) or {}
        if not row.get("ok"):
            continue
        br = row.get("br") or 0
        if br > max_br:
            max_br = br
        if row.get("flac"):
            has_flac = True
    # 取「能拿到最高码率的最低档位」，避免把 320K 记成无损档
    for lv in PROBE_LEVELS:
        row = levels.get(lv) or {}
        if row.get("ok") and (row.get("br") or 0) >= max_br and (max_br or row.get("flac")):
            best_lv = lv
            break
    if has_flac:
        best_lv = "lossless"
    return {"levels": levels, "best": best_lv, "maxBr": max_br, "flac": has_flac}


def run_probe(sid: str = "", limit: int = 3) -> dict:
    """
    跑一轮音质检测。

    分两组看结果：
      - 免费曲目：任何账号都该拿到 320K，用来确认「通道和登录是通的」
      - VIP 曲目：只有会员权益生效才会放开，是判断会员的唯一依据
    """
    if sid:
        samples = [{"id": sid, "name": "", "storedBr": 0, "fee": None}]
        # 单曲模式补一下歌名和 fee，界面上才能标出是不是 VIP 专享
        try:
            d0 = CLIENT._api_get("/api/song/detail", {"ids": f"[{sid}]"})
            s0 = (d0.get("songs") or [{}])[0] or {}
            samples[0]["name"] = s0.get("name") or ""
            samples[0]["fee"] = s0.get("fee")
        except Exception:
            pass
    else:
        samples = probe_samples_from_library(limit)
        if samples:
            # 库里样本都是普通曲目，补一首 VIP 专享的才能真正判断会员权益
            have = {s["id"] for s in samples}
            extra = [dict(s) for s in PROBE_SAMPLES
                     if s.get("fee") == 1 and s["id"] not in have][:1]
            samples += extra
        else:
            samples = [dict(s) for s in PROBE_SAMPLES]

    # 多曲目并发探测：串行 4 首 × 4 档要 8 秒以上，并发压到 2 秒内
    with ThreadPoolExecutor(max_workers=min(4, len(samples))) as pool:
        results = list(pool.map(lambda s: probe_one(s["id"]), samples))
    rows = [{**s, **r} for s, r in zip(samples, results)]

    # 汇总：每个档位「真正达到标称」的样本数 + 该档位最高实测码率
    target = {"standard": 128000, "higher": 192000, "exhigh": 320000}
    summary = {}
    for lv in PROBE_LEVELS:
        best, hits = 0, 0
        for r in rows:
            row = (r["levels"] or {}).get(lv) or {}
            if not row.get("ok"):
                continue
            br = row.get("br") or 0
            reached = row.get("flac") if lv == "lossless" else br >= target.get(lv, 0)
            if reached:
                hits += 1
                best = max(best, br)
        summary[lv] = {"br": best, "hits": hits, "total": len(rows)}

    max_br = max((r["maxBr"] for r in rows), default=0)
    has_flac = any(r["flac"] for r in rows)
    best = ""
    for lv in PROBE_LEVELS:
        if summary[lv]["br"] >= max_br and (max_br or has_flac) and summary[lv]["hits"]:
            best = lv
            break
    if has_flac:
        best = "lossless"

    # VIP 曲目单独看：有 fee=1 的样本时，它的上限才代表会员权益
    vip = [r for r in rows if r.get("fee") == 1]
    free = [r for r in rows if r.get("fee") not in (1, 4)]
    vip_max = max((r["maxBr"] for r in vip), default=0)
    free_max = max((r["maxBr"] for r in free), default=0)

    if has_flac:
        verdict = "lossless"
    elif max_br >= 320000:
        verdict = "hq"
    elif max_br > 0:
        verdict = "standard"
    else:
        verdict = "none"

    if vip_max >= 320000:
        vip_state = "ok"
    elif vip_max > 0:
        vip_state = "limited"
    else:
        vip_state = "unknown" if not vip else "none"

    return {
        "samples": rows,
        "levels": summary,
        "best": best,
        "maxBr": max_br,
        "flac": has_flac,
        "verdict": verdict,
        "vipState": vip_state,
        "vipMaxBr": vip_max,
        "freeMaxBr": free_max,
        "fromLibrary": bool(samples and samples[0].get("storedBr")),
    }


# ------------------------------------------------------------------ 本地歌单
PLAYLISTS_LOCK = threading.Lock()


def load_playlists() -> list[dict]:
    try:
        with open(PLAYLISTS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return []
    pls = data.get("playlists") if isinstance(data, dict) else data
    return [p for p in (pls or []) if isinstance(p, dict) and p.get("id")]


def save_playlists(pls: list[dict]):
    tmp = PLAYLISTS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"playlists": pls}, f, ensure_ascii=False, indent=2)
    os.replace(tmp, PLAYLISTS_FILE)


def track_index() -> dict:
    """(专辑目录, 文件名) -> 可直接播放的曲目信息。"""
    idx = {}
    for a in scan_library():
        for t in a.get("tracks") or []:
            idx[(a["dir"], t["file"])] = {
                "dir": a["dir"],
                "file": t["file"],
                "id": t.get("id"),
                "title": t.get("title") or t["file"],
                "artist": t.get("artist") or a.get("artist") or "",
                "duration": t.get("duration") or 0,
                "url": t["url"],
                "lrcUrl": t.get("lrcUrl") or "",
                "cover": a.get("cover") or "",
                "album": a.get("name") or "",
            }
    return idx


def playlist_detail(pl: dict, idx: dict | None = None) -> dict:
    """把歌单里的 (目录, 文件) 引用解析成当前可播放的曲目。"""
    idx = idx if idx is not None else track_index()
    tracks, missing = [], 0
    for ref in pl.get("tracks") or []:
        hit = idx.get((ref.get("dir") or "", ref.get("file") or ""))
        if not hit:
            missing += 1
            continue
        tracks.append(hit)
    return {
        "id": pl.get("id"),
        "name": pl.get("name") or "未命名歌单",
        "createdAt": pl.get("createdAt") or "",
        "count": len(tracks),
        "missing": missing,
        "tracks": tracks,
    }


def new_playlist_id() -> str:
    return "pl_" + uuid.uuid4().hex[:10]


# ------------------------------------------------------------------ 一键浏览器登录（CDP 取 Cookie）
BROWSER_LOCK = threading.Lock()
BROWSER_JOB: dict = {"state": "idle", "msg": "", "login": None}


def _is_exe(p: str) -> bool:
    try:
        return bool(p) and os.path.isfile(p) and os.access(p, os.X_OK)
    except OSError:
        return False


# Chromium 内核才支持 CDP 调试端口；Firefox 不行，所以只认这一族。
_CHROMIUM_NAMES = (
    "google-chrome", "google-chrome-stable", "google-chrome-beta", "google-chrome-dev",
    "chromium", "chromium-browser", "chromium-freeworld", "chrome",
    "microsoft-edge", "microsoft-edge-stable", "microsoft-edge-dev",
    "brave-browser", "brave", "vivaldi-stable", "vivaldi", "opera", "yandex-browser",
)


def find_browser() -> str | None:
    """找可用的 Chromium 内核浏览器（Chrome / Edge / Chromium / Brave / Vivaldi…）。

    查找顺序：环境变量 YS_BROWSER → 各平台常见安装路径 → PATH → snap/flatpak 导出目录。
    """
    # 0) 用户显式指定，优先级最高（装在奇怪位置时用这个，比改代码省事）
    env = (os.environ.get("YS_BROWSER") or "").strip().strip('"')
    if env:
        cand = os.path.expanduser(env)
        if _is_exe(cand):
            return cand
        print(f"[提示] YS_BROWSER={cand} 不是可执行文件，已忽略")

    cands: list[str] = []
    if os.name == "nt":
        for raw in (
            r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
            r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
            r"%LocalAppData%\Microsoft\Edge\Application\msedge.exe",
            r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
            r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
            r"%LocalAppData%\Google\Chrome\Application\chrome.exe",
        ):
            p = os.path.expandvars(raw)
            if p and "%" not in p:
                cands.append(p)
    elif sys.platform == "darwin":
        for app in ("Google Chrome", "Microsoft Edge", "Chromium", "Brave Browser",
                    "Vivaldi", "Opera"):
            cands.append(f"/Applications/{app}.app/Contents/MacOS/{app}")
            cands.append(os.path.expanduser(
                f"~/Applications/{app}.app/Contents/MacOS/{app}"))
    else:
        # 1) PATH
        for name in _CHROMIUM_NAMES:
            hit = shutil.which(name)
            if hit:
                cands.append(hit)
        # 2) 发行版/厂商固定位置
        cands += [
            "/usr/bin/google-chrome", "/usr/bin/google-chrome-stable",
            "/usr/bin/chromium", "/usr/bin/chromium-browser",
            "/usr/lib/chromium/chromium", "/usr/lib/chromium-browser/chromium-browser",
            "/opt/google/chrome/chrome",
            "/opt/microsoft/msedge/msedge",
            "/opt/brave.com/brave/brave",
            "/snap/bin/chromium", "/snap/bin/google-chrome",
        ]
        # 3) snap / flatpak 的导出目录（Ubuntu 24+、Fedora Silverblue 上很常见）
        for d in ("/snap/bin",
                  "/var/lib/flatpak/exports/bin",
                  os.path.expanduser("~/.local/share/flatpak/exports/bin")):
            if not os.path.isdir(d):
                continue
            try:
                for fn in sorted(os.listdir(d)):
                    low = fn.lower()
                    if any(k in low for k in ("chrome", "chromium", "edge", "brave",
                                              "vivaldi", "opera")):
                        cands.append(os.path.join(d, fn))
            except OSError:
                pass

    for p in cands:
        if _is_exe(p):
            return p
    return None


def browser_hint() -> str:
    """找不到浏览器时给一条能照做的提示。"""
    if os.name == "nt":
        return "装 Chrome 或 Edge，或设置环境变量 YS_BROWSER 指向浏览器 exe"
    if sys.platform == "darwin":
        return "装 Chrome / Edge，或 brew install --cask chromium"
    return ("Linux 可执行 sudo apt install chromium（Fedora: sudo dnf install chromium）；"
            "装在非标准位置时用 YS_BROWSER=/path/to/chrome ./start.sh 指定")


def has_display() -> bool:
    """能否拉起图形界面程序（Linux 纯 SSH / 容器里通常是 False）。"""
    if os.name == "nt" or sys.platform == "darwin":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


# ---------------------------------------------------------------- 关于「自动登录」
# 网易云的 MUSIC_U 是 HttpOnly：网页里的 JS 读不到，所以「书签 / 油猴自动抓 Cookie」
# 这条路是走不通的（document.cookie 里压根没有 MUSIC_U，实测过）。
# 服务端也够不着用户本机的浏览器：CDP 调试端口只监听 127.0.0.1，跨机器连不上，
# 更不该为了登录把调试端口暴露到网络上。
# 所以两条路：① 同一台机器且有图形界面 → 一键开浏览器，CDP 读 Cookie；
#            ② 远程服务器 → 在你自己浏览器登录一次，把 MUSIC_U 粘过来（见前端引导）。
# 反代 music.163.com 也不行：登录流程依赖大量绝对 URL 与 WebSocket，改写易碎。
_BROWSER_CACHE: dict = {}


def env_info() -> dict:
    """前端据此决定要不要摆出「一键登录」。"""
    if "browser" not in _BROWSER_CACHE:
        try:
            _BROWSER_CACHE["browser"] = find_browser()
        except Exception:
            _BROWSER_CACHE["browser"] = None
    b = _BROWSER_CACHE["browser"]
    return {
        "ok": True,
        "gui": has_display(),
        "browser": os.path.basename(b) if b else None,
    }


def free_port(start: int = 9400) -> int:
    for p in range(start, start + 80):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    return 0


def _cdp_json(port: int, path: str, timeout: float = 2.0):
    import urllib.request

    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _set_browser(state: str, msg: str = "", login=None):
    with BROWSER_LOCK:
        BROWSER_JOB.update(state=state, msg=msg, login=login)


def _browser_worker(port: int, proc):
    """等用户在那个窗口里登录，然后用 CDP 读 MUSIC_U 导入。

    MUSIC_U 是 HttpOnly，document.cookie 读不到，
    但 CDP 的 Storage.getCookies 能拿到（这是调试协议的正常能力）。
    """
    import websocket

    try:
        wsurl = ""
        for _ in range(80):  # 最多约 40 秒等浏览器起来
            if proc.poll() is not None:
                _set_browser("closed", "浏览器窗口已关闭")
                return
            try:
                for t in _cdp_json(port, "/json/list"):
                    if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                        wsurl = t["webSocketDebuggerUrl"]
                        break
            except Exception:
                pass
            if wsurl:
                break
            time.sleep(0.5)
        if not wsurl:
            _set_browser("fail", "连不上浏览器调试端口，请重试")
            return

        ws = websocket.create_connection(wsurl, timeout=10)
        try:
            deadline = time.time() + 480  # 8 分钟够慢慢登录
            method = "Storage.getCookies"
            while time.time() < deadline:
                if proc.poll() is not None:
                    _set_browser("closed", "浏览器窗口已关闭")
                    return
                try:
                    ws.send(json.dumps({"id": 1, "method": method}))
                    d = json.loads(ws.recv())
                except Exception:
                    time.sleep(1)
                    continue
                if d.get("error") and method == "Storage.getCookies":
                    method = "Network.getCookies"  # 老内核兜底
                    continue
                cookies = (d.get("result") or {}).get("cookies") or []
                jar = {c.get("name"): c.get("value") for c in cookies if c.get("name")}
                mu = jar.get("MUSIC_U")
                if mu:
                    raw = f"MUSIC_U={mu}"
                    if jar.get("__csrf"):
                        raw += f"; __csrf={jar['__csrf']}"
                    try:
                        with API_LOCK:
                            # 内部会先拿临时会话向网易验一遍，通过了才写正式会话
                            ok, _n, _p = CLIENT.save_cookies_from_header(raw)
                            st = {"logged": True, "user": CLIENT.user} if ok else {"logged": False}
                    except Exception as e:
                        _set_browser("fail", f"{type(e).__name__}: {e}")
                        return
                    if st.get("logged"):
                        _set_browser("ok", "登录成功", st)
                    else:
                        _set_browser("fail", "拿到 Cookie 但网易校验未通过（可能已过期）")
                    return
                time.sleep(1.2)
            _set_browser("timeout", "等太久没检测到登录，请重试")
        finally:
            try:
                ws.close()
            except Exception:
                pass
    except Exception as e:
        _set_browser("fail", f"{type(e).__name__}: {e}")
    finally:
        try:
            if proc.poll() is None:
                proc.terminate()
        except Exception:
            pass


# ------------------------------------------------------------------ HTTP 服务
# 只接受 POST / 只接受 GET 的接口清单：方法用错时给「怎么调才对」的提示，
# 而不是甩一句「未知接口」——在地址栏里敲 /api/login/browser 就是这种情况。
POST_ONLY = {
    "/api/album/preview", "/api/album/download", "/api/artist/preview",
    "/api/artist/download", "/api/playlist/preview", "/api/playlist/download",
    "/api/job/cancel", "/api/login/cookie", "/api/login/browser", "/api/logout",
    "/api/album/reveal", "/api/playlists/create", "/api/playlists/rename",
    "/api/playlists/delete", "/api/playlists/add", "/api/playlists/remove",
    "/api/pick-dir", "/api/settings", "/api/shutdown",
}
GET_ONLY = {
    "/api/state", "/api/library", "/api/jobs", "/api/playlists",
    "/api/playlists/m3u", "/api/quality/probe", "/api/lyric", "/api/album/zip",
}


class Handler(BaseHTTPRequestHandler):
    server_version = "NeteaseAlbumTool/1.0"
    protocol_version = "HTTP/1.1"
    # 半开连接（比如浏览器被强杀、网线拔掉）最多占线程 60 秒
    timeout = 60

    # ---------- 输出助手 ----------
    def _send(self, body: bytes, ctype: str, status: int = 200, extra: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, status: int = 200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(data, "application/json; charset=utf-8", status)

    def _err(self, msg: str, status: int = 400):
        self._json({"ok": False, "error": msg}, status)

    def log_message(self, fmt, *args):
        if os.environ.get("NCM_DEBUG"):
            sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    # ---------- 路由 ----------
    def do_GET(self):
        try:
            self._route_get()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            try:
                self._err(_err_text(e), 500)
            except Exception:
                pass

    def do_POST(self):
        try:
            self._route_post()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            try:
                self._err(_err_text(e), 500)
            except Exception:
                pass

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        raw = self.rfile.read(n)
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    def _browser_status(self):
        """一键登录的进度快照。GET / POST 都允许，前端怎么调都不会 404。"""
        with BROWSER_LOCK:
            return self._json(
                {
                    "ok": True,
                    "state": BROWSER_JOB.get("state"),
                    "msg": BROWSER_JOB.get("msg"),
                    "login": BROWSER_JOB.get("login"),
                }
            )

    def _route_get(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        qs = {}
        for part in (parsed.query or "").split("&"):
            if "=" in part:
                k, v = part.split("=", 1)
                qs[unquote(k)] = unquote(v)

        if path in ("/", "/index.html"):
            return self._static("index.html")
        if path.startswith("/static/"):
            return self._static(path[len("/static/"):])
        if path.startswith("/media/"):
            rel = path[len("/media/"):]
            return self._serve_media(rel)
        if path == "/api/state":
            albums = scan_library()
            return self._json({
                "ok": True,
                "login": get_login(),
                "albums": albums,
                "artists": artist_index(albums),
                "settings": load_settings(),
                "hasMutagen": HAVE_MUTAGEN,
                "libraryPath": lib_dir(),
            })
        if path == "/api/library":
            albums = scan_library()
            return self._json({"ok": True, "albums": albums,
                               "artists": artist_index(albums)})
        if path == "/api/jobs":
            with JOBS_LOCK:
                jobs = sorted(JOBS.values(), key=lambda j: j.created, reverse=True)
                return self._json({"ok": True, "jobs": [j.snapshot() for j in jobs[:12]]})
        if path == "/api/playlists":
            idx = track_index()
            with PLAYLISTS_LOCK:
                pls = load_playlists()
            return self._json({
                "ok": True,
                "playlists": [playlist_detail(p, idx) for p in pls],
            })
        if path == "/api/playlists/m3u":
            pid = qs.get("id", "")
            with PLAYLISTS_LOCK:
                pl = next((p for p in load_playlists() if p.get("id") == pid), None)
            if not pl:
                return self._err("歌单不存在", 404)
            root = lib_dir()
            lines = ["#EXTM3U"]
            for ref in pl.get("tracks") or []:
                fp = os.path.join(root, ref.get("dir") or "", ref.get("file") or "")
                if not os.path.exists(fp):
                    continue
                lines.append(f"#EXTINF:-1,{ref.get('title') or ref.get('file')}")
                lines.append(fp)
            body = ("\n".join(lines) + "\n").encode("utf-8-sig")
            fname = quote(f"{pl.get('name') or 'playlist'}.m3u8")
            return self._send(
                body,
                "audio/x-mpegurl; charset=utf-8",
                extra={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"},
            )
        if path == "/api/quality/probe":
            sid = (qs.get("id") or "").strip()
            st = get_login()
            try:
                res = run_probe(sid)
            except Exception as e:
                return self._err(_err_text(e))
            return self._json({"ok": True, "login": st, "song": sid, **res})
        if path == "/api/lyric":
            p = qs.get("p", "")
            fp = self._safe_lib_path(p)
            if not fp or not os.path.exists(fp):
                return self._json({"ok": True, "lrc": ""})
            with open(fp, "r", encoding="utf-8", errors="replace") as f:
                return self._json({"ok": True, "lrc": f.read()})
        if path == "/api/album/zip":
            return self._zip(qs.get("dir", ""))
        if path == "/api/login/browser/status":
            return self._browser_status()
        if path == "/api/env":
            return self._json(env_info())
        if path == "/api/album/reveal":
            return self._err("请用 POST")
        if path in POST_ONLY:
            return self._err(f"{path} 只接受 POST 请求：别在地址栏直接打开，"
                             f"回到页面点对应按钮即可", 405)
        return self._err(f"未知接口 {self.command} {path}", 404)

    def _route_post(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        body = self._body()

        if path == "/api/album/preview":
            return self._preview(body)
        if path == "/api/artist/preview":
            return self._artist_preview(body)
        if path == "/api/artist/download":
            return self._artist_download(body)
        if path == "/api/playlist/preview":
            return self._playlist_preview(body)
        if path == "/api/playlist/download":
            return self._playlist_download(body)
        if path == "/api/job/cancel":
            jid = str(body.get("id") or "")
            with JOBS_LOCK:
                j = JOBS.get(jid)
            if not j:
                return self._err("任务不存在")
            j.cancel()
            return self._json({"ok": True})
        if path == "/api/album/download":
            return self._download_start(body)
        if path == "/api/login/cookie":
            raw = str(body.get("cookie") or "")
            low = raw.lower()
            # 最常见的误操作：把书签/脚本代码当成 Cookie 粘进来。它里面确实有
            # "MUSIC_U" 这几个字，乱猜会得到「无效」，直接点明才省事。
            if low.lstrip().startswith("javascript:") or "document.cookie" in low:
                return self._json({
                    "ok": False,
                    "error": "这粘的是脚本代码，不是 Cookie。要的是 F12 → Application → "
                             "Cookies → https://music.163.com 里 MUSIC_U 那一行的 Value",
                })
            ok, n, pairs = CLIENT.save_cookies_from_header(raw)
            if not pairs.get("MUSIC_U"):
                return self._json({
                    "ok": False,
                    "error": "这段内容里没找到 MUSIC_U。请确认复制的是 MUSIC_U 的 Value"
                             "（一长串字母数字，通常 600~900 字符），不是名字或别的 Cookie",
                })
            if not ok:
                return self._json({
                    "ok": False,
                    "error": "网易判定这份 Cookie 未登录（已过期或没复制全），"
                             "原有登录态未改动；" + cookie_facts(pairs),
                })
            st = get_login()
            return self._json({"ok": True, "count": n, "login": st})
        if path == "/api/login/browser":
            with BROWSER_LOCK:
                if BROWSER_JOB.get("state") == "running":
                    return self._json({"ok": True, "state": "running"})
            if not has_display():
                return self._err("这台机器没有图形界面（服务器 / 容器），开不了浏览器窗口。"
                                 "请切到「本地浏览器」登录：在你自己电脑上登录，登录态回传过来")
            exe = find_browser()
            if not exe:
                return self._err("没找到 Chromium 内核浏览器（Chrome / Edge / Chromium / Brave）。"
                                 + browser_hint() + "。也可以切到「本地浏览器」登录")
            try:
                import websocket  # noqa: F401
            except Exception:
                return self._err("缺少 websocket-client，请执行：python -m pip install websocket-client")
            port = free_port()
            if not port:
                return self._err("没有可用端口，请重试")
            profile = os.path.join(ROOT, "data", "browser-profile")
            os.makedirs(profile, exist_ok=True)
            args = [
                exe,
                f"--remote-debugging-port={port}",
                f"--user-data-dir={profile}",
                "--no-first-run",
                "--no-default-browser-check",
                "--new-window",
                "https://music.163.com/#/login",
            ]
            # 以 root 跑的容器 / 服务器，Chromium 不加 --no-sandbox 会直接退出
            if os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() == 0:
                args.insert(1, "--no-sandbox")
            try:
                proc = subprocess.Popen(
                    args,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except Exception as e:
                return self._err(f"启动浏览器失败：{e}")
            _set_browser("running", "请在弹出的浏览器窗口里登录")
            threading.Thread(target=_browser_worker, args=(port, proc), daemon=True).start()
            return self._json({"ok": True, "state": "running"})
        if path == "/api/login/browser/status":
            return self._browser_status()
        if path == "/api/logout":
            CLIENT.logout()
            return self._json({"ok": True, "login": {"logged": False}})
        if path == "/api/album/reveal":
            d = str(body.get("dir") or "")
            fp = self._safe_lib_path(d)
            if not fp or not os.path.isdir(fp):
                return self._err("目录不存在")
            return self._json({"ok": True, "opened": reveal(fp)})
        if path == "/api/playlists/create":
            name = str(body.get("name") or "").strip() or "新歌单"
            with PLAYLISTS_LOCK:
                pls = load_playlists()
                pl = {
                    "id": new_playlist_id(),
                    "name": name[:60],
                    "createdAt": time.strftime("%Y-%m-%d %H:%M"),
                    "tracks": [],
                }
                pls.append(pl)
                save_playlists(pls)
            return self._json({"ok": True, "id": pl["id"], "name": pl["name"]})
        if path == "/api/playlists/rename":
            pid = str(body.get("id") or "")
            name = str(body.get("name") or "").strip()
            if not name:
                return self._err("名称不能为空")
            with PLAYLISTS_LOCK:
                pls = load_playlists()
                hit = next((p for p in pls if p.get("id") == pid), None)
                if not hit:
                    return self._err("歌单不存在", 404)
                hit["name"] = name[:60]
                save_playlists(pls)
            return self._json({"ok": True, "name": name[:60]})
        if path == "/api/playlists/delete":
            pid = str(body.get("id") or "")
            with PLAYLISTS_LOCK:
                pls = load_playlists()
                left = [p for p in pls if p.get("id") != pid]
                if len(left) == len(pls):
                    return self._err("歌单不存在", 404)
                save_playlists(left)
            return self._json({"ok": True})
        if path == "/api/playlists/add":
            pid = str(body.get("id") or "")
            refs = body.get("tracks") or []
            if not isinstance(refs, list) or not refs:
                return self._err("没有要加入的曲目")
            added, dup = 0, 0
            with PLAYLISTS_LOCK:
                pls = load_playlists()
                pl = next((p for p in pls if p.get("id") == pid), None)
                if not pl:
                    return self._err("歌单不存在", 404)
                have = {(r.get("dir"), r.get("file")) for r in pl.get("tracks") or []}
                for r in refs:
                    key = (str(r.get("dir") or ""), str(r.get("file") or ""))
                    if not key[0] or not key[1]:
                        continue
                    if key in have:
                        dup += 1
                        continue
                    have.add(key)
                    pl.setdefault("tracks", []).append({
                        "dir": key[0],
                        "file": key[1],
                        "title": str(r.get("title") or "")[:200],
                    })
                    added += 1
                save_playlists(pls)
            return self._json({"ok": True, "added": added, "dup": dup,
                               "count": len(pl.get("tracks") or [])})
        if path == "/api/playlists/remove":
            pid = str(body.get("id") or "")
            dir_ = str(body.get("dir") or "")
            file_ = str(body.get("file") or "")
            with PLAYLISTS_LOCK:
                pls = load_playlists()
                pl = next((p for p in pls if p.get("id") == pid), None)
                if not pl:
                    return self._err("歌单不存在", 404)
                before = len(pl.get("tracks") or [])
                pl["tracks"] = [r for r in pl.get("tracks") or []
                                if not (r.get("dir") == dir_ and r.get("file") == file_)]
                save_playlists(pls)
            return self._json({"ok": True, "removed": before - len(pl["tracks"])})
        if path == "/api/pick-dir":
            start = str(body.get("start") or lib_dir())
            picked = pick_directory(start)
            if picked is None:
                if LAST_PICK_ERROR == PICK_NO_TK:
                    return self._err("系统缺少 tkinter（Linux 请装 python3-tk），"
                                     "请直接把路径粘贴到输入框")
                if LAST_PICK_ERROR == PICK_NO_DISPLAY:
                    return self._err("当前环境没有图形界面，请直接把路径粘贴到输入框")
                return self._err("打不开系统选择框，请直接把路径粘贴到输入框")
            return self._json({"ok": True, "path": picked})
        if path == "/api/settings":
            s = load_settings()
            if body.get("quality") in QUALITY:
                s["quality"] = body["quality"]
            if "libraryDir" in body:
                raw = str(body.get("libraryDir") or "").strip().strip('"')
                if not raw:
                    s.pop("libraryDir", None)
                else:
                    p = os.path.abspath(os.path.expanduser(raw))
                    try:
                        os.makedirs(p, exist_ok=True)
                        probe = os.path.join(p, ".ncm_write_test")
                        with open(probe, "w", encoding="utf-8") as f:
                            f.write("ok")
                        os.remove(probe)
                    except Exception as e:
                        return self._err(f"这个目录不可写：{e}")
                    s["libraryDir"] = p
            save_settings(s)
            return self._json({
                "ok": True,
                "settings": s,
                "libraryPath": lib_dir(),
                "albums": len(scan_library()),
            })
        if path == "/api/shutdown":
            self._json({"ok": True})
            threading.Timer(0.4, lambda: os._exit(0)).start()
            return
        if path in GET_ONLY:
            return self._err(f"{path} 只接受 GET 请求，直接在浏览器打开即可", 405)
        return self._err(f"未知接口 {self.command} {path}", 404)

    # ---------- 具体处理 ----------
    def _artist_preview(self, body):
        raw = str(body.get("id") or body.get("url") or "").strip()
        aid = parse_artist_id(raw) or (raw if raw.isdigit() else None)
        if not aid:
            return self._err("没识别出歌手 ID，请粘贴形如 https://music.163.com/#/artist/album?id=123456 的链接")
        try:
            with API_LOCK:
                d = CLIENT.artist_all_albums(aid)
        except Exception as e:
            return self._err(f"获取歌手专辑失败：{_err_text(e)}")
        artist = d.get("artist") or {}
        albums = d.get("albums") or []
        if not albums:
            return self._err("这位歌手没有可下载的专辑")

        lib = {str(a.get("id")): (a.get("count") or 0) for a in scan_library()}
        out = []
        for a in albums:
            pt = a.get("publishTime")
            size = as_int(a.get("size") or 0, 0)
            have = lib.get(str(a.get("id")), 0)
            out.append({
                "id": a.get("id"),
                "name": a.get("name") or "",
                "cover": cover_big(a.get("picUrl") or "", 300),
                "year": time.strftime("%Y", time.localtime(pt / 1000)) if pt else "",
                "type": a.get("type") or "专辑",
                "count": size,
                "downloaded": have,
                "complete": bool(size) and have >= size,
            })
        avatar = artist.get("picUrl") or artist.get("avatar") or artist.get("img1v1Url") or ""
        return self._json({
            "ok": True,
            "artist": {
                "id": artist.get("id") or aid,
                "name": artist.get("name") or "",
                "avatar": cover_big(avatar, 300),
                "albumSize": artist.get("albumSize") or len(out),
                "briefDesc": artist.get("briefDesc") or "",
            },
            "albums": out,
            "total": len(out),
            "settings": load_settings(),
        })

    def _artist_download(self, body):
        raw = str(body.get("id") or body.get("url") or "").strip()
        aid = parse_artist_id(raw) or (raw if raw.isdigit() else None)
        if not aid:
            return self._err("歌手 ID 无效")
        only = [str(x) for x in (body.get("albums") or [])]
        try:
            with API_LOCK:
                d = CLIENT.artist_all_albums(aid)
        except Exception as e:
            return self._err(f"获取歌手专辑失败：{_err_text(e)}")
        artist = d.get("artist") or {}
        albums = [a for a in (d.get("albums") or []) if not only or str(a.get("id")) in only]
        if not albums:
            return self._err("没有选中任何专辑")
        quality = body.get("quality") or load_settings().get("quality") or "320"
        avatar = artist.get("picUrl") or artist.get("avatar") or artist.get("img1v1Url") or ""
        job = BatchJob(
            {"name": artist.get("name") or "歌手", "avatar": cover_big(avatar, 200)},
            albums, quality, bool(body.get("force")),
        )
        with JOBS_LOCK:
            JOBS[job.id] = job
        job.start()
        return self._json({"ok": True, "job": job.snapshot()})

    # ---------- 歌单 ----------
    def _playlist_preview(self, body):
        raw = str(body.get("id") or body.get("url") or "").strip()
        pid = parse_playlist_id(raw) or (raw if raw.isdigit() else None)
        if not pid:
            return self._err("没识别出歌单 ID，请粘贴形如 https://music.163.com/#/playlist?id=123456 的链接")
        try:
            with API_LOCK:
                d = CLIENT.playlist(pid)
        except Exception as e:
            return self._err(f"获取歌单失败：{_err_text(e)}")

        pl = d.get("playlist") or {}
        songs = d.get("songs") or []
        if not pl:
            return self._err(f"没找到歌单 {pid}，私密歌单需要先登录")
        if not songs:
            return self._err("这个歌单是空的")

        have_ids = set()
        for a in scan_library():
            for t in a["tracks"]:
                have_ids.add(str(t.get("id")))

        tracks = []
        have = 0
        for s in songs:
            sid = s.get("id")
            al = s.get("al") or {}
            if not al.get("id"):
                continue
            ex = str(sid) in have_ids
            have += 1 if ex else 0
            tracks.append({
                "id": sid,
                "title": s.get("name") or "",
                "artist": " / ".join([a.get("name") for a in (s.get("ar") or []) if a.get("name")]) or "未知",
                "album": al.get("name") or "",
                "albumId": al.get("id"),
                "duration": s.get("dt") or 0,
                "fee": s.get("fee"),
                "exists": ex,
            })
        if not tracks:
            return self._err("这个歌单里的曲目都没有专辑归属，暂不支持")

        albums, _ = playlist_groups(songs)
        creator = pl.get("creator") or {}
        return self._json({
            "ok": True,
            "playlist": {
                "id": pl.get("id") or pid,
                "name": pl.get("name") or "歌单",
                "cover": cover_big(pl.get("coverImgUrl") or "", 500),
                "creator": creator.get("nickname") or "",
                "creatorAvatar": cover_big(creator.get("avatarUrl") or "", 100),
                "count": len(tracks),
                "total": d.get("total") or len(tracks),
                "albumCount": len(albums),
                "description": pl.get("description") or "",
                "playCount": pl.get("playCount") or 0,
                "updateTime": pl.get("updateTime") or 0,
            },
            "tracks": tracks,
            "stats": {"have": have, "total": len(tracks)},
            "settings": load_settings(),
        })

    def _playlist_download(self, body):
        raw = str(body.get("id") or body.get("url") or "").strip()
        pid = parse_playlist_id(raw) or (raw if raw.isdigit() else None)
        if not pid:
            return self._err("歌单 ID 无效")
        raw_only = body.get("tracks")
        only = {str(x) for x in (raw_only or [])}
        if raw_only is not None and not only:
            return self._err("没有选中任何曲目")
        try:
            with API_LOCK:
                d = CLIENT.playlist(pid)
        except Exception as e:
            return self._err(f"获取歌单失败：{_err_text(e)}")

        songs = [s for s in (d.get("songs") or []) if not only or str(s.get("id")) in only]
        if not songs:
            return self._err("没有选中任何曲目")
        albums, picks = playlist_groups(songs)
        if not albums:
            return self._err("这些曲目没有专辑归属，暂不支持")

        quality = body.get("quality") or load_settings().get("quality") or "320"
        pl = d.get("playlist") or {}
        job = BatchJob(
            {"name": pl.get("name") or "歌单", "avatar": cover_big(pl.get("coverImgUrl") or "", 200)},
            albums, quality, bool(body.get("force")), picks=picks, kind="playlist",
        )
        with JOBS_LOCK:
            JOBS[job.id] = job
        job.start()
        return self._json({"ok": True, "job": job.snapshot()})

    def _preview(self, body):
        raw = str(body.get("id") or body.get("url") or "").strip()
        if "playlist" in raw.lower():
            return self._err("这是歌单链接，请用歌单下载（粘贴 /#/playlist?id=... ）")
        aid = parse_album_id(raw)
        if not aid:
            return self._err("没识别出专辑 ID，请粘贴形如 https://music.163.com/#/album?id=123456 的链接")
        try:
            with API_LOCK:
                d = CLIENT.album(aid)
        except Exception as e:
            return self._err(f"没找到专辑 {aid}：{_err_text(e)}")
        album = d.get("album") or {}
        songs = d.get("songs") or []
        if not album:
            return self._err("专辑不存在或已下架")

        info = album_info_from(album, songs)
        tracks = build_track_list(songs, album, library_index(aid))
        return self._json({
            "ok": True,
            "album": {
                "id": info["id"],
                "name": info["name"],
                "artist": info["artist"],
                "year": info["year"],
                "company": info["company"],
                "description": info["description"],
                "cover": cover_big(info["cover"], 600),
                "count": len(tracks),
                "downloaded": sum(1 for t in tracks if t["exists"]),
            },
            "tracks": tracks,
            "settings": load_settings(),
        })

    def _download_start(self, body):
        raw = str(body.get("id") or body.get("url") or "").strip()
        aid = parse_album_id(raw)
        if not aid:
            return self._err("专辑 ID 无效")
        try:
            with API_LOCK:
                d = CLIENT.album(aid)
        except Exception as e:
            return self._err(f"没找到专辑 {aid}：{_err_text(e)}")
        album = d.get("album") or {}
        songs = d.get("songs") or []
        if not album or not songs:
            return self._err("专辑不存在或已下架")

        info = album_info_from(album, songs)
        only = [str(x) for x in (body.get("tracks") or [])] or None
        tracks = build_track_list(songs, album, library_index(aid), only)
        if not tracks:
            return self._err("没有可下载的曲目")

        quality = body.get("quality") or load_settings().get("quality") or "320"
        job = Job(info, tracks, quality, bool(body.get("force")))
        with JOBS_LOCK:
            JOBS[job.id] = job
        job.start()
        return self._json({"ok": True, "job": job.snapshot()})

    # ---------- 文件服务 ----------
    def _static(self, rel: str):
        rel = rel.split("?")[0]
        fp = os.path.normpath(os.path.join(STATIC, rel))
        if not fp.startswith(STATIC) or not os.path.isfile(fp):
            return self._err("not found", 404)
        ctype = mimetypes.guess_type(fp)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        with open(fp, "rb") as f:
            data = f.read()
        self._send(data, ctype)

    def _safe_lib_path(self, rel: str) -> str | None:
        rel = unquote(rel).lstrip("/").replace("\\", "/")
        root = os.path.normpath(lib_dir())
        fp = os.path.normpath(os.path.join(root, rel))
        # 只比较字符串前缀会放过 /music/library2 这种同前缀的兄弟目录，
        # POSIX 下更是直接越界（..\../ 之类的相对路径），用 commonpath 判定归属。
        try:
            if os.path.commonpath([root, fp]) != root:
                return None
        except ValueError:  # Windows 跨盘符
            return None
        return fp

    def _serve_media(self, rel: str):
        fp = self._safe_lib_path(rel)
        if not fp or not os.path.isfile(fp):
            return self._err("not found", 404)
        ctype = mimetypes.guess_type(fp)[0] or "application/octet-stream"
        if ctype == "audio/mpeg":
            pass
        size = os.path.getsize(fp)
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        status = 200
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng.strip())
            if m:
                if m.group(1):
                    start = int(m.group(1))
                if m.group(2):
                    end = min(int(m.group(2)), size - 1)
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Cache-Control", "public, max-age=3600")
        self.end_headers()
        try:
            with open(fp, "rb") as f:
                f.seek(start)
                left = length
                while left > 0:
                    chunk = f.read(min(256 * 1024, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _zip(self, d: str):
        fp = self._safe_lib_path(d)
        if not fp or not os.path.isdir(fp):
            return self._err("目录不存在")
        name = os.path.basename(fp.rstrip("/\\")) or "album"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
            for base, _, files in os.walk(fp):
                for fn in files:
                    full = os.path.join(base, fn)
                    rel = os.path.relpath(full, fp)
                    try:
                        z.write(full, arcname=os.path.join(name, rel))
                    except OSError:
                        pass
        data = buf.getvalue()
        fn_enc = quote(name + ".zip")
        self._send(
            data,
            "application/zip",
            extra={"Content-Disposition": f"attachment; filename=\"album.zip\"; filename*=UTF-8''{fn_enc}"},
        )


def reveal(path: str) -> bool:
    """在系统文件管理器里打开目录。"""
    try:
        if os.name == "nt":
            os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            # 桌面环境下 xdg-open 最通用；没有就按常见文件管理器依次试
            for cmd in ("xdg-open", "gio", "nautilus", "dolphin", "thunar", "nemo"):
                exe = shutil.which(cmd)
                if not exe:
                    continue
                args = [exe, "open", path] if cmd == "gio" else [exe, path]
                subprocess.Popen(args, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
                return True
            return False
        return True
    except Exception:
        return False


def pick_port(prefer: int = 8971) -> int:
    for p in [prefer] + list(range(prefer + 1, prefer + 20)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", p))
                return p
            except OSError:
                continue
    return 0


class QuietServer(ThreadingHTTPServer):
    """本地单机服务：浏览器提前断开（WinError 10053/10054）属于正常现象，
    不该把 traceback 打到控制台。只有真正的 bug 才输出。"""

    daemon_threads = True

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError)):
            return
        if os.environ.get("NCM_DEBUG"):
            super().handle_error(request, client_address)

    def handle_one_request(self):
        # 读请求行阶段的对端断开（RST）由这里兜住
        try:
            super().handle_one_request()
        except (ConnectionError, TimeoutError):
            self.close_connection = True


def lan_ip() -> str:
    """取本机的局域网地址（不发包，只是让内核选出口网卡）。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return ""


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    # 默认只监听本机：这个工具能读你的音乐库、能看到登录态，不该默认暴露到网上。
    # 服务器 / 容器里想从别的机器直接访问，用 YS_HOST=0.0.0.0 显式打开。
    host = (os.environ.get("YS_HOST") or "127.0.0.1").strip() or "127.0.0.1"
    bind = "0.0.0.0" if host in ("0.0.0.0", "*", "all") else host
    try:
        port = int(os.environ.get("YS_PORT") or 0) or pick_port()
    except ValueError:
        port = pick_port()
    srv = QuietServer((bind, port), Handler)
    url = f"http://127.0.0.1:{port}/"
    print("=" * 56)
    print("  云笙 YunSheng 已启动")
    print(f"  地址: {url}")
    if bind == "0.0.0.0":
        ip = lan_ip()
        print(f"  监听: 0.0.0.0:{port}" + (f"  →  http://{ip}:{port}/" if ip else ""))
        print("  提示: 已对其他机器开放，仅在可信网络里这么用")
    print(f"  音乐库: {lib_dir()}")
    print(f"  标签写入: {'开启' if HAVE_MUTAGEN else '未安装 mutagen，跳过'}")
    print("  登录方式: 本地浏览器回传（推荐） / 粘贴 Cookie")
    print("  关闭窗口或按 Ctrl+C 退出")
    print("=" * 56)
    if os.environ.get("NCM_NO_BROWSER") == "1":
        pass
    elif not has_display():
        # 没有图形界面时别让 webbrowser 去拉 w3m/lynx，那会直接占住终端
        print("  未检测到图形界面，请手动在浏览器打开上面的地址")
    else:
        threading.Timer(0.8, lambda: reveal_url(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出")


def reveal_url(url: str):
    try:
        import webbrowser

        webbrowser.open(url)
    except Exception:
        pass


if __name__ == "__main__":
    main()
