"""
给下载好的音频写入标签（标题 / 艺术家 / 专辑 / 封面 / 歌词）。
没装 mutagen 时自动跳过，不影响主流程。
"""
from __future__ import annotations

import os

try:
    from mutagen import File as MutaFile
    from mutagen.flac import FLAC, Picture
    from mutagen.id3 import APIC, ID3, TALB, TIT2, TPE1, TRCK, TDRC, USLT, TPOS
    from mutagen.mp4 import MP4, MP4Cover

    HAVE_MUTAGEN = True
except Exception:  # pragma: no cover
    HAVE_MUTAGEN = False


def _cover_bytes(cover_path: str | None) -> bytes | None:
    if not cover_path or not os.path.exists(cover_path):
        return None
    try:
        with open(cover_path, "rb") as f:
            return f.read()
    except OSError:
        return None


def tag_audio(
    path: str,
    title: str,
    artist: str,
    album: str,
    album_artist: str = "",
    track_no: int | None = None,
    disc_no: int | None = None,
    year: str = "",
    cover_path: str | None = None,
    lyric: str | None = None,
) -> bool:
    """写入标签，失败只记录不抛出。"""
    if not HAVE_MUTAGEN:
        return False
    try:
        ext = os.path.splitext(path)[1].lower()
        pic = _cover_bytes(cover_path)

        if ext == ".mp3":
            try:
                tags = ID3(path)
            except Exception:
                tags = ID3()
            tags.delall("TIT2")
            tags.add(TIT2(encoding=3, text=title))
            tags.delall("TPE1")
            tags.add(TPE1(encoding=3, text=artist))
            tags.delall("TALB")
            tags.add(TALB(encoding=3, text=album))
            if album_artist:
                tags.delall("TPE2")
                from mutagen.id3 import TPE2

                tags.add(TPE2(encoding=3, text=album_artist))
            if track_no:
                tags.delall("TRCK")
                tags.add(TRCK(encoding=3, text=str(track_no)))
            if disc_no:
                tags.delall("TPOS")
                tags.add(TPOS(encoding=3, text=str(disc_no)))
            if year:
                tags.delall("TDRC")
                tags.add(TDRC(encoding=3, text=year))
            if lyric:
                tags.delall("USLT")
                tags.add(USLT(encoding=3, lang="chi", desc="", text=lyric))
            if pic:
                tags.delall("APIC")
                mime = "image/png" if pic[:4] == b"\x89PNG" else "image/jpeg"
                tags.add(APIC(encoding=3, mime=mime, type=3, desc="Cover", data=pic))
            tags.save(path, v2_version=3)
            return True

        if ext == ".flac":
            audio = FLAC(path)
            audio["title"] = title
            audio["artist"] = artist
            audio["album"] = album
            if album_artist:
                audio["albumartist"] = album_artist
            if track_no:
                audio["tracknumber"] = str(track_no)
            if disc_no:
                audio["discnumber"] = str(disc_no)
            if year:
                audio["date"] = year
            if lyric:
                audio["lyrics"] = lyric
            audio.clear_pictures()
            if pic:
                p = Picture()
                p.type = 3
                p.mime = "image/png" if pic[:4] == b"\x89PNG" else "image/jpeg"
                p.desc = "Cover"
                p.data = pic
                audio.add_picture(p)
            audio.save()
            return True

        if ext in (".m4a", ".mp4"):
            audio = MP4(path)
            audio["\xa9nam"] = title
            audio["\xa9ART"] = artist
            audio["\xa9alb"] = album
            if album_artist:
                audio["aART"] = album_artist
            if track_no:
                audio["trkn"] = [(track_no, 0)]
            if disc_no:
                audio["disk"] = [(disc_no, 0)]
            if year:
                audio["\xa9day"] = year
            if lyric:
                audio["\xa9lyr"] = lyric
            if pic:
                fmt = MP4Cover.FORMAT_PNG if pic[:4] == b"\x89PNG" else MP4Cover.FORMAT_JPEG
                audio["covr"] = [MP4Cover(pic, imageformat=fmt)]
            audio.save()
            return True

        # 其它格式（ape/wav 等）尝试通用方式
        audio = MutaFile(path, easy=True)
        if audio is None:
            return False
        audio["title"] = title
        audio["artist"] = artist
        audio["album"] = album
        if track_no:
            audio["tracknumber"] = str(track_no)
        audio.save()
        return True
    except Exception:
        return False
