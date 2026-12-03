"""
网易云音乐 API 客户端 —— 纯 Python 实现，仅依赖 requests。

包含：
  * weapi 加密（AES-128-CBC + RSA，无需第三方加密库）
  * 专辑详情 / 歌曲直链 / 歌词
  * 会话 Cookie 持久化与登录态校验

仅供个人备份自己有权收听的内容使用，请遵守网易云音乐用户协议与版权法规。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import random
import re
import string
import time

import requests

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
BASE = "https://music.163.com"
REFERER = "https://music.163.com/"

# ---- weapi 加密常量 ----
_MODULUS = (
    "00e0b509f6259df8642dbc35662901477df22677ec152b5ff68ace615bb7b7251"
    "52153b3ab17a876aea8a5aa76d2e417629ec4ee341f56135fccf695280104e03"
    "12ecbda92557c93870114af6c9d05c4f7f0c3685b7a46bee255932575cce10b4"
    "24d813cfe4875d3e82047b97ddef52741d546b8e289dc6935b3ece0462db0a2"
    "2b8e7"
)
_PUBKEY = "010001"
_NONCE = "0CoJUm6Qyw8W8jud"
_IV = "0102030405060708"


# ---------------------------------------------------------------- AES-128-CBC
def _xtime(a: int) -> int:
    a <<= 1
    if a & 0x100:
        a ^= 0x11B
    return a & 0xFF


def _gmul(a: int, b: int) -> int:
    p = 0
    while b:
        if b & 1:
            p ^= a
        a = _xtime(a)
        b >>= 1
    return p


def _build_sbox() -> list[int]:
    inv = [0] * 256
    for x in range(1, 256):
        for y in range(1, 256):
            if _gmul(x, y) == 1:
                inv[x] = y
                break
    box = [0] * 256
    for x in range(256):
        b = inv[x]
        s = b
        for i in range(1, 5):
            s ^= ((b << i) | (b >> (8 - i))) & 0xFF
        box[x] = s ^ 0x63
    return box


SBOX = _build_sbox()


def _expand_key(key: bytes) -> list[int]:
    w = [list(key[i * 4:i * 4 + 4]) for i in range(4)]
    rcon = 1
    for i in range(4, 44):
        t = list(w[i - 1])
        if i % 4 == 0:
            t = [SBOX[b] for b in (t[1:] + t[:1])]
            t[0] ^= rcon
            rcon = _xtime(rcon)
        w.append([w[i - 4][j] ^ t[j] for j in range(4)])
    flat: list[int] = []
    for col in w:
        flat.extend(col)
    return flat


def _shift_rows(s: list[int]) -> list[int]:
    out = [0] * 16
    for r in range(4):
        for c in range(4):
            out[c * 4 + r] = s[((c + r) % 4) * 4 + r]
    return out


def _mix_columns(s: list[int]) -> list[int]:
    out = [0] * 16
    for c in range(4):
        i = c * 4
        a0, a1, a2, a3 = s[i], s[i + 1], s[i + 2], s[i + 3]
        out[i] = _gmul(a0, 2) ^ _gmul(a1, 3) ^ a2 ^ a3
        out[i + 1] = a0 ^ _gmul(a1, 2) ^ _gmul(a2, 3) ^ a3
        out[i + 2] = a0 ^ a1 ^ _gmul(a2, 2) ^ _gmul(a3, 3)
        out[i + 3] = _gmul(a0, 3) ^ a1 ^ a2 ^ _gmul(a3, 2)
    return out


def _encrypt_block(block: bytes, rk: list[int]) -> bytes:
    s = [block[i] ^ rk[i] for i in range(16)]
    for rnd in range(1, 10):
        s = [SBOX[b] for b in s]
        s = _shift_rows(s)
        s = _mix_columns(s)
        s = [s[i] ^ rk[rnd * 16 + i] for i in range(16)]
    s = [SBOX[b] for b in s]
    s = _shift_rows(s)
    s = [s[i] ^ rk[160 + i] for i in range(16)]
    return bytes(s)


def _aes_cbc_b64(text: str, key: str) -> str:
    raw = text.encode("utf-8")
    pad = 16 - len(raw) % 16
    raw += bytes([pad]) * pad
    rk = _expand_key(key.encode("utf-8"))
    iv = list(_IV.encode("utf-8"))  # ASCII "0102030405060708"，共 16 字节
    out = bytearray()
    prev = iv
    for i in range(0, len(raw), 16):
        blk = bytes(x ^ y for x, y in zip(raw[i:i + 16], prev))
        cur = _encrypt_block(blk, rk)
        out.extend(cur)
        prev = list(cur)
    return base64.b64encode(bytes(out)).decode("ascii")


def _rsa_encrypt(text: str) -> str:
    data = text[::-1].encode("utf-8")
    m = int.from_bytes(data, "big")
    c = pow(m, int(_PUBKEY, 16), int(_MODULUS, 16))
    return format(c, "x").zfill(256)


def weapi(payload: dict) -> dict:
    """把业务参数加密成 weapi 需要的 params / encSecKey。"""
    text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    secret = "".join(random.choices(string.ascii_letters + string.digits, k=16))
    return {
        "params": _aes_cbc_b64(_aes_cbc_b64(text, _NONCE), secret),
        "encSecKey": _rsa_encrypt(secret),
    }


# ---------------------------------------------------------------- eapi（客户端通道）
# 手机 App 走的就是这条通道。部分会员权益（尤其手机端活动领取的 VIP）在服务端是
# 按「客户端身份」发放的，用网页接口请求会被降级，用这里就能拿到账号应有的音质。
_EAPI_KEY = "e82ckenh8dichen8"
_EAPI_HOST = "https://interface.music.163.com"
_EAPI_UA = (
    "NeteaseMusic/9.1.00.240222163545(8001000);Dalvik/2.1.0 "
    "(Linux; U; Android 13; zh-cn; MI 9 Build/QKQ1.190825.002)"
)

# 界面里的音质选项 -> 接口 level 参数
LEVEL_BY_QUALITY = {
    "128": "standard",
    "192": "higher",
    "320": "exhigh",
    "lossless": "lossless",
}
_LEVEL_BY_BR = {128000: "standard", 192000: "higher", 320000: "exhigh", 999000: "lossless"}


def level_of(quality) -> str:
    """把 '320' / 320000 / 'lossless' 统一成接口要的 level。"""
    if isinstance(quality, int):
        return _LEVEL_BY_BR.get(quality, "exhigh")
    return LEVEL_BY_QUALITY.get(str(quality), "exhigh")


def aes_ecb_hex(text: str, key: str) -> str:
    """AES-128-ECB + PKCS7，输出大写十六进制。eapi 用它加密 params。"""
    raw = text.encode("utf-8")
    pad = 16 - len(raw) % 16
    raw += bytes([pad]) * pad
    rk = _expand_key(key.encode("utf-8"))
    out = bytearray()
    for i in range(0, len(raw), 16):
        out += _encrypt_block(raw[i:i + 16], rk)
    return out.hex().upper()


def eapi_params(path: str, payload: dict) -> dict:
    """把 /api/xxx 的业务参数封装成 eapi 的 {params}。

    注意：摘要里用的是 /api/ 路径，真正 POST 的地址才是 /eapi/ 前缀。
    """
    text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.md5(f"nobody{path}use{text}md5forencrypt".encode("utf-8")).hexdigest()
    data = f"{path}-36cd479b6b5-{text}-36cd479b6b5-{digest}"
    return {"params": aes_ecb_hex(data, _EAPI_KEY)}


# ---------------------------------------------------------------- 客户端
class ApiError(RuntimeError):
    """接口不可用（空响应 / 非 JSON / 5xx / 限流）。

    消息本身就是给用户看的中文说明，上层直接塞进任务失败原因即可，
    不要再拼 `JSONDecodeError: Expecting value: line 1 column 1` 这种噪声。
    """


def _json_of(resp, what: str = "接口") -> dict:
    """把响应体解析成 JSON，空内容或 HTML 报错页时抛出可读异常。"""
    text = (resp.text or "").strip()
    if not text:
        raise ApiError(f"{what}没有返回内容（HTTP {resp.status_code}），稍后重试")
    try:
        data = json.loads(text)
    except ValueError:
        head = " ".join(text[:80].split())
        raise ApiError(f"{what}返回了异常内容（HTTP {resp.status_code}）：{head}")
    if isinstance(data, dict):
        return data
    return {"data": data}


# 网易云的 MUSIC_U 是 HttpOnly，网页里的 JS 读不到（书签、油猴都不行），
# 只能人工从开发者工具取一次。于是粘进来的东西五花八门，这里统一还原成 Cookie 串。
_RE_CURL_H = re.compile(r"""(?:-H|--header)\s+['"]\s*cookie:\s*([^'"]+?)\s*['"]""", re.I)
_RE_CURL_B = re.compile(r"""(?:^|\s)(?:-b|--cookie)\s+['"]([^'"]+?)['"]""", re.I)
_RE_COOKIE_HDR = re.compile(r"""^\s*cookie:\s*(.+?)\s*$""", re.I | re.M)
# Cookie 名按 RFC 6265：可见 ASCII 里去掉分隔符那批
_RE_COOKIE_NAME = re.compile(r"^[A-Za-z0-9_\-\.]{1,64}$")


def _valid_cookie(k: str, v: str) -> bool:
    """挡掉从网页里误粘进来的垃圾。

    以前不做校验，把一段 javascript: 书签代码粘进来会被按 ; 和 = 拆成
    "if(c.indexOf('MUSIC_U"、"javascript:(functi" 这类键名，requests 发请求时
    直接 UnicodeEncodeError，而且会一直留在 cookie jar 里污染后续所有请求。
    """
    if not _RE_COOKIE_NAME.match(k or "") or not v:
        return False
    if len(v) > 4096:
        return False
    return all(32 <= ord(ch) < 127 for ch in v)


def extract_cookie_text(text: str) -> str:
    """把「从浏览器复制出来的任何东西」还原成 "k=v; k=v"。

    支持：整段 Cookie、单行头、DevTools Application 里复制的纯值或整行（tab 分隔）、
    Network 面板的 "cookie: ..." 请求头、右键 Copy as cURL 的整条命令。
    """
    t = (text or "").strip()
    if not t:
        return ""
    m = _RE_CURL_H.search(t) or _RE_CURL_B.search(t) or _RE_COOKIE_HDR.search(t)
    if m:
        return m.group(1).strip()
    if "\t" in t:
        # DevTools 的 Cookies 表格：Name  Value  Domain  Path ...（复制整行会带制表符）
        for line in t.splitlines():
            cols = [c.strip() for c in line.split("\t")]
            if len(cols) >= 2 and cols[0].upper() == "MUSIC_U" and cols[1]:
                return "MUSIC_U=" + cols[1]
    return t


class NetEase:
    def __init__(self, cookie_file: str | None = None):
        self.cookie_file = cookie_file
        self.s = requests.Session()
        self.s.headers.update({
            "User-Agent": UA,
            "Referer": REFERER,
            "Origin": BASE,
            "Accept": "*/*",
            "Accept-Language": "zh-CN,zh;q=0.9",
        })
        self.user: dict | None = None
        if cookie_file and os.path.exists(cookie_file):
            self._load_cookie()

    # ---- cookie 持久化 ----
    def _load_cookie(self):
        try:
            with open(self.cookie_file, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return
        for k, v in (data.get("cookies") or {}).items():
            # 老版本可能存进过垃圾键名，加载时先挡一道
            if _valid_cookie(k, "" if v is None else str(v)):
                self.s.cookies.set(k, v, domain=".music.163.com")
        self.user = data.get("user")

    def _save_cookie(self):
        if not self.cookie_file:
            return
        os.makedirs(os.path.dirname(self.cookie_file), exist_ok=True)
        cookies = {c.name: c.value for c in self.s.cookies}
        with open(self.cookie_file, "w", encoding="utf-8") as f:
            json.dump({"cookies": cookies, "user": self.user}, f, ensure_ascii=False, indent=2)

    def save_cookies_from_header(self, raw: str) -> tuple[bool, int, dict]:
        """从浏览器复制的 Cookie 字符串导入。

        兼容多种粘贴方式（见 extract_cookie_text）：
        - 整段 "MUSIC_U=xxx; __csrf=yyy"
        - 单行 "MUSIC_U=xxx"
        - DevTools 里只复制的值（很长、不含分隔符）→ 当作 MUSIC_U
        - DevTools 的 "cookie: ..." 请求头 / "Copy as cURL" 的整条命令

        返回 (是否成功, 写入数量, 解析出的 cookie 对)。

        关键：先在临时会话里向网易验一遍，通过了才写进正式会话。
        粘错一次就把现有登录态顶掉，是很糟的体验（之前就是这么掉线的）。
        """
        raw = extract_cookie_text(raw)
        if not raw:
            return False, 0, {}

        pairs: dict[str, str] = {}
        solo = (";" not in raw and " " not in raw and "=" not in raw and len(raw) >= 40)
        if solo:
            pairs["MUSIC_U"] = raw
        else:
            for part in raw.replace("\n", ";").split(";"):
                if "=" not in part:
                    continue
                k, v = part.split("=", 1)
                k, v = k.strip().strip('"'), v.strip().strip('"')
                if _valid_cookie(k, v):
                    pairs[k] = v
        if not pairs.get("MUSIC_U"):
            return False, 0, pairs

        probe = NetEase(None)          # 不读磁盘，纯临时会话
        for k, v in pairs.items():
            probe.s.cookies.set(k, v, domain=".music.163.com")
        try:
            st = probe.login_status()
        except Exception:
            st = {"logged": False}
        if not st.get("logged"):
            return False, 0, pairs     # 一份都不写，旧登录态原样保留

        self._prune_cookies()
        for k, v in pairs.items():
            self.s.cookies.set(k, v, domain=".music.163.com")
        self.user = probe.user
        self._save_cookie()
        return True, len(pairs), pairs

    def _prune_cookies(self) -> int:
        """清掉名字不合法的 cookie（旧版本误粘留下的垃圾，会导致请求编码失败）。"""
        bad = [c for c in list(self.s.cookies) if not _RE_COOKIE_NAME.match(c.name or "")]
        for c in bad:
            try:
                self.s.cookies.clear(c.domain, c.path, c.name)
            except Exception:
                pass
        return len(bad)

    def logout(self):
        self.s.cookies.clear()
        self.user = None
        self._save_cookie()

    # ---- 通用请求 ----
    def _request(self, method: str, url: str, *, what: str = "接口",
                 tries: int = 3, **kw) -> dict:
        """带重试的请求 + 容错解析。

        网易云偶发返回空 body / 502 / 风控 403，直接 `r.json()` 会抛
        JSONDecodeError，一路冒到下载列表里非常难读。这里统一转成可读的
        ApiError，并对瞬时故障自动退避重试。
        """
        last: Exception | None = None
        for i in range(max(1, tries)):
            try:
                r = self.s.request(method, url, **kw)
            except requests.RequestException as e:
                last = ApiError(f"{what}连接失败（{type(e).__name__}），请检查网络")
            else:
                if r.status_code >= 500:
                    last = ApiError(f"{what}暂时不可用（HTTP {r.status_code}），稍后重试")
                elif r.status_code in (403, 429):
                    last = ApiError(f"{what}被限流（HTTP {r.status_code}），请过一会儿再试")
                else:
                    try:
                        return _json_of(r, what)
                    except ApiError as e:
                        last = e
            if i < tries - 1:
                time.sleep(0.4 * (i + 1))
        raise last or ApiError(f"{what}无响应，稍后重试")

    def _weapi_post(self, path: str, payload: dict, timeout: int = 15,
                    tries: int = 3) -> dict:
        data = dict(payload)
        data.setdefault("csrf_token", "")
        return self._request(
            "POST",
            BASE + path,
            what="网易云接口",
            data=weapi(data),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=timeout,
            tries=tries,
        )

    def _api_get(self, path: str, params: dict | None = None, timeout: int = 15,
                 tries: int = 3) -> dict:
        return self._request(
            "GET", BASE + path, what="网易云接口",
            params=params, timeout=timeout, tries=tries,
        )

    def _eapi_post(self, path: str, payload: dict, timeout: int = 15,
                   tries: int = 3) -> dict:
        """走客户端（手机）通道。path 用 /api/ 前缀，内部自动换成 /eapi/ 地址。"""
        jar = {c.name: c.value for c in self.s.cookies if "163.com" in (c.domain or "")}
        jar.update({"os": "android", "appver": "9.1.00", "channel": "netease"})
        return self._request(
            "POST",
            _EAPI_HOST + "/eapi" + path[4:],
            what="客户端接口",
            data=eapi_params(path, payload),
            cookies=jar,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "User-Agent": _EAPI_UA,
                "Referer": "https://music.163.com/",
            },
            timeout=timeout,
            tries=tries,
        )

    # ---- 业务接口 ----
    def album(self, album_id: int | str) -> dict:
        """专辑详情 + 完整曲目。"""
        try:
            d = self._api_get(f"/api/v1/album/{album_id}")
            if d.get("album"):
                return d
        except Exception:
            pass
        return self._weapi_post(f"/weapi/v1/album/{album_id}", {})

    def playlist(self, playlist_id: int | str, page_size: int = 500) -> dict:
        """
        歌单详情 + 全量曲目。
        返回 {playlist, songs, total}。超过 1000 首时用 /api/playlist/track/all 补齐。
        """
        pid = str(playlist_id)
        try:
            d = self._api_get("/api/v6/playlist/detail", {"id": pid, "n": 1000}, timeout=25)
        except Exception:
            d = {}
        pl = d.get("playlist") or {}
        songs = list(pl.get("tracks") or [])
        try:
            total = int(pl.get("trackCount") or 0) or len(songs)
        except (TypeError, ValueError):
            total = len(songs)

        if total > len(songs):
            seen = {s.get("id") for s in songs}
            offset = len(songs)
            for _ in range(40):
                if len(songs) >= total:
                    break
                try:
                    d2 = self._api_get(
                        "/api/playlist/track/all",
                        {"id": pid, "limit": page_size, "offset": offset},
                        timeout=25,
                    )
                except Exception:
                    break
                batch = d2.get("songs") or []
                if not batch:
                    break
                for s in batch:
                    if s.get("id") in seen:
                        continue
                    seen.add(s.get("id"))
                    songs.append(s)
                offset += len(batch)
                if len(batch) < page_size:
                    break
        return {"playlist": pl, "songs": songs, "total": total or len(songs)}

    def album_ids_of_song(self):  # 预留
        return []

    def song_url(self, song_id: int | str, quality="320") -> dict:
        """
        取单曲播放地址，返回 data[0]（url / br / size / code / fee / channel）。

        通道顺序：
          1. eapi 客户端通道 —— 手机端领取的会员权益在这条路上才被认；
          2. 网页 v1 接口（带 level，能拿无损）；
          3. 老的 br 接口（兜底）。
        """
        sid = str(song_id)
        level = level_of(quality)
        payload = {"ids": f"[{sid}]", "level": level, "encodeType": "flac", "csrf_token": ""}
        tried = []

        # 通道是降级链，每条只试 1 次：任一条通了就返回，全挂也只会慢一点点
        # 1) 客户端通道
        try:
            d = self._eapi_post("/api/song/enhance/player/url/v1", payload, tries=1)
            item = (d.get("data") or [{}])[0] or {}
            if item.get("url"):
                item["channel"] = "eapi"
                item["level"] = level
                return item
            tried.append(item)
        except Exception as e:
            tried.append({"code": f"eapi:{type(e).__name__}", "msg": str(e)})

        # 2) 网页 v1
        try:
            d2 = self._api_get(
                "/api/song/enhance/player/url/v1",
                {"ids": f"[{sid}]", "level": level, "encodeType": "flac"},
                tries=1,
            )
            item = (d2.get("data") or [{}])[0] or {}
            if item.get("url"):
                item["channel"] = "web"
                item["level"] = level
                return item
            tried.append(item)
        except Exception as e:
            tried.append({"code": f"web:{type(e).__name__}", "msg": str(e)})

        # 3) 老接口（br）
        br = quality if isinstance(quality, int) else {
            "128": 128000, "192": 192000, "320": 320000, "lossless": 999000
        }.get(str(quality), 320000)
        try:
            d3 = self._api_get("/api/song/enhance/player/url",
                              {"ids": f"[{sid}]", "br": br}, tries=1)
            item = (d3.get("data") or [{}])[0] or {}
            if item.get("url"):
                item["channel"] = "web-old"
                item["level"] = level
                return item
            tried.append(item)
        except Exception as e:
            tried.append({"code": f"web-old:{type(e).__name__}", "msg": str(e)})

        # 全失败：返回信息量最大的那条，便于上层给原因
        for it in tried:
            if it.get("code") in (403, -110, 404) or it.get("fee") == 4:
                return it
        return tried[-1] if tried else {}

    def probe_quality(self, song_id: int | str, levels=None) -> dict:
        """
        逐个音质档位试一遍，看这首曲目在当前账号下实际能拿到什么。

        注意两个容易误判的点：
          - `freeTrialInfo` 有值时拿到的是 30 秒试听片段，`url` 依然存在，
            但绝不能算「可用」，否则会把试听当成整首。
          - `br` 只反映码率，320K 与无损 FLAC 都是常见结果，需结合 `type`
            判断是否真拿到了无损。
        """
        sid = str(song_id)
        levels = levels or ["standard", "higher", "exhigh", "lossless"]
        out = {}
        for lv in levels:
            row = {"br": 0, "size": 0, "code": None, "freeTrial": False,
                   "type": None, "ok": False, "flac": False, "via": None}
            for name, fn in (
                ("eapi", lambda: self._eapi_post(
                    "/api/song/enhance/player/url/v1",
                    {"ids": f"[{sid}]", "level": lv, "encodeType": "flac"}, tries=1)),
                ("web", lambda: self._api_get(
                    "/api/song/enhance/player/url/v1",
                    {"ids": f"[{sid}]", "level": lv, "encodeType": "flac"}, tries=1)),
            ):
                try:
                    it = (fn().get("data") or [{}])[0] or {}
                except Exception:
                    continue
                if not (it.get("url") or it.get("code") in (403, -110)):
                    continue
                trial = bool(it.get("freeTrialInfo"))
                fmt = (it.get("type") or "").lower()
                br = it.get("br") or 0
                row = {
                    "br": br,
                    "size": it.get("size") or 0,
                    "code": it.get("code"),
                    "freeTrial": trial,
                    "type": it.get("type"),
                    "via": name,
                    "ok": bool(it.get("url")) and not trial,
                    "flac": bool(it.get("url")) and not trial
                            and (fmt == "flac" or br > 320000),
                }
                break
            out[lv] = row
        return out

    def lyric(self, song_id: int | str) -> dict:
        try:
            return self._api_get(
                "/api/song/lyric", {"id": song_id, "lv": 1, "kv": 1, "tv": -1}
            )
        except Exception:
            return {}

    def artist(self, artist_id: int | str) -> dict:
        """歌手信息。"""
        try:
            return self._api_get(f"/api/artist/head/info/get", {"id": artist_id})
        except Exception:
            return {}

    def artist_albums(self, artist_id: int | str, offset: int = 0, limit: int = 50) -> dict:
        """歌手专辑列表（分页）。返回 artist / hotAlbums / more。"""
        try:
            d = self._api_get(
                f"/api/artist/albums/{artist_id}",
                {"limit": limit, "offset": offset, "total": "true"},
                timeout=25,
            )
            if d.get("hotAlbums") is not None:
                return d
        except Exception:
            pass
        return self._weapi_post(
            f"/weapi/artist/albums/{artist_id}",
            {"limit": limit, "offset": offset, "total": True},
        )

    def artist_all_albums(self, artist_id: int | str, page_size: int = 50,
                          max_pages: int = 80) -> dict:
        """翻页取全量专辑，按 id 去重。"""
        albums: list[dict] = []
        seen: set = set()
        artist: dict = {}
        offset = 0
        for _ in range(max_pages):
            d = self.artist_albums(artist_id, offset=offset, limit=page_size)
            if not artist:
                artist = d.get("artist") or {}
            got = d.get("hotAlbums") or []
            if not got:
                break
            for a in got:
                if a.get("id") in seen:
                    continue
                seen.add(a.get("id"))
                albums.append(a)
            if not d.get("more"):
                break
            offset += len(got)
        total = artist.get("albumSize")
        return {"artist": artist, "albums": albums, "total": total or len(albums)}

    def song_detail(self, ids: list) -> dict:
        payload = {"c": json.dumps([{"id": i} for i in ids]), "ids": json.dumps(ids)}
        return self._weapi_post("/weapi/v3/song/detail", payload)

    # ---- 登录 ----
    def login_status(self) -> dict:
        try:
            d = self._api_get("/api/w/nuser/account/get")
        except Exception as e:
            # 网络问题不该被当成「Cookie 过期」，否则用户会去反复重取 Cookie
            return {"logged": False, "error": f"查登录态失败：{type(e).__name__}"}
        profile = d.get("profile") or {}
        if profile.get("userId"):
            self.user = {
                "id": profile.get("userId"),
                "nickname": profile.get("nickname"),
                "avatar": profile.get("avatarUrl"),
                "vip": (d.get("account") or {}).get("vipType", 0),
            }
            self._save_cookie()
            return {"logged": True, "user": self.user}
        self.user = None
        code = d.get("code")
        return {"logged": False,
                "error": f"网易判定为未登录（code={code}）" if code not in (None, 200) else "网易判定为未登录"}


def parse_playlist_id(text: str) -> str | None:
    """从歌单链接里解析歌单 id（/playlist?id=、/discover/playlist 等）。"""
    import re

    text = str(text or "").strip()
    if not text or "playlist" not in text.lower():
        return None
    m = re.search(r"playlist[^0-9]{0,24}(\d{3,})", text, re.I)
    return m.group(1) if m else None


def parse_artist_id(text: str) -> str | None:
    """从歌手页链接里解析歌手 id（/artist、/artist/album）。"""
    import re

    text = str(text or "").strip()
    if not text or "artist" not in text.lower():
        return None
    m = re.search(r"artist[^0-9]{0,24}(\d{3,})", text, re.I)
    return m.group(1) if m else None


def parse_album_id(text: str) -> str | None:
    """从专辑链接里解析 album id，也接受纯数字。"""
    import re

    text = str(text or "").strip()
    if not text:
        return None
    if "artist" in text.lower():
        return None  # 歌手页交给 parse_artist_id
    if "playlist" in text.lower():
        return None  # 歌单交给 parse_playlist_id
    m = re.search(r"album[^0-9]{0,10}(\d{3,})", text, re.I)
    if m:
        return m.group(1)
    if text.isdigit() and len(text) >= 3:
        return text
    m = re.search(r"[?&#]id=(\d{3,})", text)
    return m.group(1) if m else None


if __name__ == "__main__":
    # 自检：AES 标准向量
    rk = _expand_key(bytes.fromhex("000102030405060708090a0b0c0d0e0f"))
    ct = _encrypt_block(bytes.fromhex("00112233445566778899aabbccddeeff"), rk)
    assert ct.hex() == "69c4e0d86a7b0430d8cdb78070b4c55a", ct.hex()
    print("AES-128 自检通过")

    c = NetEase()
    a = c.album(398706178)
    print("专辑:", a["album"]["name"], "曲目数:", len(a.get("songs") or []))
    u = c.song_url(a["songs"][0]["id"])
    print("直链:", (u.get("url") or "")[:80], "| br:", u.get("br"), "| code:", u.get("code"))
