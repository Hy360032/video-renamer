"""renamer.py 整合参考版：probe → 规则+guessit → 套模板 → 预览/执行/撤销 → TMDB 补中文名"""
import argparse
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from uuid import uuid4
from collections import defaultdict
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from string import Formatter

import requests
import yaml
from babelfish import Language, LanguageReverseError
from guessit import guessit

FOLDER_TPL = "{title} ({year}) {{tmdb-{tmdbid}}}"
FILE_TPL = "{title}.{year}.{region}.{season_episode}.{videoFormat}.{resourceType}.{release_type}.{effect}.{videoCodec}.{bit_depth}.{fps}.{audioCodec}-{releaseGroup}{fileExt}"
VIDEO_EXTS = {".mkv", ".mp4", ".avi", ".ts", ".m2ts", ".mov", ".wmv", ".webm", ".flv"}
SUB_EXTS = {".srt", ".ass", ".ssa", ".sub"}
BASE = "https://api.themoviedb.org/3"
CACHE_PATH = Path.home() / "Documents" / "Renamer" / "tmdb_cache.json"
CACHE_ENABLED = False
CACHE_HOURS = 72


def _run_ffprobe(path, ffprobe_path=None):
    exe = str(Path(ffprobe_path).resolve()) if ffprobe_path else shutil.which("ffprobe")
    if not exe:
        raise RuntimeError("ffprobe not in PATH")
    if ffprobe_path and not Path(exe).is_file():
        raise RuntimeError(f"找不到指定的 ffprobe：{exe}")
    p = subprocess.run([exe, "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if p.returncode != 0:
        raise RuntimeError(p.stderr.strip()[:300])
    return json.loads(p.stdout)


def _frac_to_float(f):
    if not f or f in ("0/0", "N/A"):
        return None
    try:
        return float(Fraction(f))
    except (ValueError, ZeroDivisionError):
        return None


def _has_side_data(streams, *needles):
    for s in streams:
        for sd in s.get("side_data_list", []) or []:
            text = json.dumps(sd, ensure_ascii=False).lower()
            if any(n.lower() in text for n in needles):
                return True
    return False


def probe(path, ffprobe_path=None):
    data = _run_ffprobe(path, ffprobe_path)
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    fmt = data.get("format", {})
    if video is None:
        raise RuntimeError("no video stream")
    tags = {key.upper(): value for key, value in (video.get("tags") or {}).items()}
    container_tags = {key.upper(): value for key, value in (fmt.get("tags") or {}).items()}
    width = int(video.get("width", 0) or 0)
    ct = (video.get("color_transfer") or "").lower()
    dovi = _has_side_data(data.get("streams", []), "dovi", "dolby vision")
    hdr10plus = _has_side_data(data.get("streams", []), "hdr10+", "smpte2094-40")
    if dovi and ct == "smpte2084":
        hdr = "DV.HDR"
    elif dovi:
        hdr = "DV"
    elif hdr10plus:
        hdr = "HDR10+"
    elif ct == "smpte2084":
        hdr = "HDR"
    elif ct == "arib-std-b67":
        hdr = "HLG"
    else:
        hdr = "SDR"
    return {
        "resolution": "2160p" if width >= 3000 else "1080p" if width >= 1400 else "720p" if width >= 900 else "480p" if width >= 640 else f"{width}p",
        "width": width,
        "height": int(video.get("height", 0) or 0),
        "hdr": hdr,
        "video_codec_raw": (video.get("codec_name") or "").lower(),
        "frame_rate": round(fps, 3) if (fps := _frac_to_float(video.get("avg_frame_rate"))) is not None else None,
        **_audio_fields([_ff_audio(stream) for stream in data.get("streams", []) if stream.get("codec_type") == "audio"], "ffprobe"),
        "pix_fmt": video.get("pix_fmt"),
        "bits_per_raw_sample": video.get("bits_per_raw_sample"),
        "source_titles": [container_tags.get("TITLE"), tags.get("TITLE"), container_tags.get("ORIGINAL_FILENAME")],
        "bluray_video": tags.get("SOURCE_ID") == "001011",
        "video_encoder": tags.get("ENCODER", ""),
        "video_bitrate": int(video.get("bit_rate", 0) or 0) or None,
        "total_bitrate": int(fmt.get("bit_rate", 0) or 0) or None,
    }


LOCK_RE = re.compile(r"\{\[([^\]]*)\]\}")
CAP_RE = re.compile(r"\\(\d+)(@([+-])(\d+))?")
CN_NUM = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
          "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _cn_to_int(s):
    s = s.strip()
    if s.isdigit():
        return int(s)
    total, unit = 0, 1
    for ch in s:
        if ch == "十":
            total += (unit if unit else 1) * 10
            unit = 0
        elif ch == "百":
            total += (unit if unit else 1) * 100
            unit = 0
        else:
            unit = CN_NUM.get(ch, 0)
    return total + unit


REMOTE_PREFIXES = ("http://", "https://")
REMOTE_TIMEOUT = 10
REMOTE_MAX_BYTES = 4 * 1024 * 1024


def is_remote_source(source):
    """规则来源是否为 http/https 远程地址。"""
    return bool(source) and str(source).strip().lower().startswith(REMOTE_PREFIXES)


def _rule_cache_dir():
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    cache = Path(base) / "Pianjian" / "rules_cache"
    cache.mkdir(parents=True, exist_ok=True)
    return cache


def _cache_file(url, suffix):
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
    return _rule_cache_dir() / (digest + suffix)


def _decode_text(raw):
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise RuntimeError("规则文件编码无法识别，请使用 UTF-8")


def _reject_html(text, url):
    head = text.lstrip()[:200].lower()
    if head.startswith("<!doctype html") or head.startswith("<html"):
        raise RuntimeError(f"该地址返回的是网页而不是规则文件：{url}")


def fetch_remote_text(url, *, timeout=REMOTE_TIMEOUT, max_bytes=REMOTE_MAX_BYTES,
                      cache_file=None, retries=1):
    """下载远程文本，失败时回退到上一次成功的缓存副本。

    返回 (text, info)。info["source"] 为 "remote"（下载成功）或 "cache"（用缓存）。
    """
    error = None
    for _attempt in range(retries + 1):
        try:
            request = urllib.request.Request(url, headers={
                "User-Agent": "Pianjian/rules (+https://github.com/Hy360032/video-renamer)",
                "Accept": "text/plain, application/x-yaml, */*",
            })
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raise RuntimeError(f"远程文件过大（超过 {max_bytes // 1024} KB）：{url}")
            text = _decode_text(raw)
            _reject_html(text, url)
            if cache_file is not None:
                try:
                    tmp = cache_file.with_suffix(cache_file.suffix + ".tmp")
                    tmp.write_text(text, encoding="utf-8")
                    os.replace(tmp, cache_file)
                except OSError:
                    pass
            return text, {"source": "remote", "url": url, "bytes": len(raw)}
        except (urllib.error.URLError, urllib.error.HTTPError, OSError, RuntimeError) as exc:
            error = exc
    if cache_file is not None and cache_file.is_file():
        try:
            return cache_file.read_text(encoding="utf-8-sig"), {
                "source": "cache", "url": url, "error": str(error),
                "mtime": cache_file.stat().st_mtime,
            }
        except OSError:
            pass
    raise RuntimeError(f"远程规则获取失败：{url}（{error}）")


def read_source_text(source):
    """读取规则来源（本地文件或远程 URL），返回 (text, info)。"""
    if not source:
        return "", {"source": "empty", "label": "未设置（使用内置默认）"}
    target = str(source).strip()
    if is_remote_source(target):
        suffix = Path(urllib.parse.urlparse(target).path).suffix.lower() or ".txt"
        return fetch_remote_text(target, cache_file=_cache_file(target, suffix))
    local = Path(target).expanduser()
    if not local.is_file():
        raise RuntimeError(f"找不到规则文件：{target}")
    return local.read_text(encoding="utf-8-sig"), {"source": "local", "path": str(local),
                                                   "label": f"本地文件 {local.name}"}


def _parse_rules(text):
    rules = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if " => " in s:
            left, right = s.split(" => ", 1)
            rules.append((left, right))
    return rules


def load_rules(source):
    """加载识别规则；source 可为本地路径或 http(s) 地址。"""
    text, _info = read_source_text(source)
    return _parse_rules(text)


def load_recognition(rules_path=None, options_path=None):
    rules = load_rules(rules_path) if rules_path else []
    cfg = {}
    if options_path:
        text, _info = read_source_text(options_path)
        cfg = yaml.safe_load(text)
        if cfg is None:
            cfg = {}
        if not isinstance(cfg, dict):
            raise ValueError(f"GuessIt 配置须为 YAML 映射：{options_path}")
    return rules, cfg


def describe_source(source, kind="rules"):
    """读取来源并返回摘要，供设置页“检查规则来源”使用。"""
    text, info = read_source_text(source)
    if info.get("source") == "empty":
        return {"label": "未设置（使用内置默认）", "warning": None, "info": info}
    if kind == "options":
        cfg = yaml.safe_load(text) or {}
        if not isinstance(cfg, dict):
            raise ValueError("GuessIt 配置须为 YAML 映射")
        label = f"{info.get('label', info['source'])} · {len(cfg)} 个配置段"
    else:
        label = f"{info.get('label', info['source'])} · {len(_parse_rules(text))} 条规则"
    warning = None
    if info["source"] == "cache":
        warning = f"远程获取失败，已使用缓存（{info.get('error', '')}）"
    return {"label": label, "warning": warning, "info": info}


def _expand(repl, m):
    def rep(mm):
        idx = int(mm.group(1))
        try:
            val = m.group(idx)
        except IndexError:
            val = ""
        if mm.group(2):
            sign = mm.group(3) or "+"
            n = int(mm.group(4) or 0)
            try:
                val = str(int(val) + (n if sign == "+" else -n))
            except ValueError:
                pass
        return val or ""
    return CAP_RE.sub(rep, repl)


def _parse_lock(text):
    m = LOCK_RE.search(text)
    if not m:
        return None
    fields = {}
    for part in m.group(1).split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            fields[k.strip()] = v.strip()
    return {
        "tmdbid": int(fields["tmdbid"]) if "tmdbid" in fields else None,
        "type": fields.get("type"),
        "season": int(fields["s"]) if "s" in fields else None,
        "episode": int(fields["e"]) if "e" in fields else None,
    }


def apply_rules(filename, rules):
    working = filename
    lock = None
    for pat, repl in rules:
        m = re.search(pat, working)
        if not m:
            continue
        expanded = _expand(repl, m)
        parsed = _parse_lock(expanded)
        if parsed is not None:
            lock = parsed
            working = (working[:m.start()] + working[m.end():]).strip(" .-")
            break
        else:
            working = re.sub(pat, lambda mm: _expand(repl, mm), working)
    return working, lock


def chinese_fallback(filename):
    season = None
    episode = None
    sm = re.search(r"第\s*([0-9一二三四五六七八九十百零两]+)\s*[季部]", filename)
    if sm:
        season = _cn_to_int(sm.group(1))
    em = re.search(r"第\s*([0-9一二三四五六七八九十百零两]+)\s*[集話话回]", filename)
    if em:
        episode = _cn_to_int(em.group(1))
    return season, episode


# Restrict region codes to release metadata, away from titles, audio languages and groups.
REGION_PATTERN = re.compile(
    r"(?i)(?:^|[ ._-])(?:19|20)\d{2}[ ._-]+[\[(]?"
    r"(GER|DEU|USA|UK|GBR|FRA|ITA|ESP|JPN|KOR|HKG|TWN|CHN|AUS|CAN|NLD|RUS|THA|SGP)"
    r"[\])]?[ ._-]+(?=\d{3,4}[pi]\b|blu-?ray\b|uhd\b|remux\b|web[- .]?dl\b)"
)


def parse_one(filename, rules, cfg):
    original_name = filename
    working, lock = apply_rules(filename, rules)
    if lock is not None:
        try:
            g = guessit(original_name, cfg)
        except Exception:
            g = {}
        season = lock.get("season") if lock.get("season") is not None else g.get("season")
        episode = lock.get("episode") if lock.get("episode") is not None else g.get("episode")
        ptype = lock.get("type") or g.get("type") or ("tv" if episode is not None else "movie")
    else:
        try:
            g = guessit(working, cfg)
        except Exception:
            g = {}
        zh_s, zh_e = chinese_fallback(working)
        season = g.get("season") if g.get("season") is not None else zh_s
        episode = g.get("episode") if g.get("episode") is not None else zh_e
        ptype = "episode" if episode is not None or season is not None else (g.get("type") or "movie")
    part = re.fullmatch(r'P([1-9][0-9]{0,3})-\1[-_.\s]+.+', Path(working).stem, re.I)
    if part and not lock and episode is None:
        season, episode, ptype = season if season is not None else 1, int(part[1]), 'episode'
    return {
        "title": '' if part and not lock else g.get("title") or "",
        "part_filename": bool(part and not lock),
        "type": ptype,
        "season": season,
        "episode": episode,
        "year": g.get("year"),
        "region": match[1].upper() if (match := REGION_PATTERN.search(original_name)) else "",
        "source": g.get("source") or "",
        "release_group": g.get("release_group") or "",
        "edition": g.get("edition") or "",
        "release_type": "REMUX" if ("Remux" in (g.get("other") or []) or
                                    re.search(r"(?i)blu-?ray[ ._-]+remux\b", original_name)) else "",
        "lock": lock,
        "original_name": original_name,
    }


def fmt_episode_part(prefix, value):
    return f"{prefix}{int(value):02d}" if value is not None else ""


def fmt_season_episode(season, episode):
    if season is not None and episode is not None:
        return f"S{int(season):02d}E{int(episode):02d}"
    if episode is not None:
        return f"E{int(episode):02d}"
    return ""


def fmt_effect(hdr):
    return (hdr or "SDR").replace(".", " ")


def fmt_video_codec(raw, original_filename=""):
    name = (original_filename or "").lower()
    if "x265" in name:
        return "x265"
    if "x264" in name:
        return "x264"
    return {"hevc": "HEVC", "h264": "AVC", "av1": "AV1", "vp9": "VP9"}.get(raw, raw.upper())


def fmt_resource_type(source):
    if not source:
        return ""
    key = str(source).lower()
    if ("ultra" in key or "uhd" in key) and ("blu-ray" in key or "bluray" in key):
        return "Ultra HD BluRay"
    if "blu-ray" in key or "bluray" in key:
        return "BluRay"
    return {"webrip": "WEBRip", "bdrip": "BDRip", "web": "WEB-DL", "web-dl": "WEB-DL",
            "remux": "Remux", "hdtv": "HDTV"}.get(key, str(source).upper())


AUDIO_POLICIES = ("最高音质优先", "默认音轨优先", "第一条音轨", "指定语言优先")
LOSSLESS = {"TrueHD", "DTS-HD MA", "FLAC", "LPCM", "ALAC"}
CHANNELS = {8: "7.1", 7: "6.1", 6: "5.1", 5: "5.0", 4: "4.0", 3: "2.1", 2: "2.0", 1: "1.0"}


def _audio_track(raw, profile, count, layout, language, default, title, auxiliary=False):
    count = int(count) if str(count).isdigit() else 0
    channels = CHANNELS.get(count, "")
    layout = layout or ""
    if match := re.match(r"^(\d+\.\d+)", layout):
        channels = match[1]
    elif count and len(layout.split()) == count and "L" in layout.split():
        lfe = int("LFE" in layout.upper().split())
        channels = f"{count-lfe}.{lfe}"
    commentary = re.search(r"commentary|audio description|导演评论|導演評論|解说音轨|口述影像|视障", title or "", re.I)
    return dict(audio_codec_raw=(raw or "").lower(), audio_profile=profile, audio_channels=channels,
                count=count, language=language or "und", default=bool(default), auxiliary=bool(auxiliary or commentary))


def _mi_audio(track):
    def field(name):
        return getattr(track, name, None) or ""

    profile = " ".join(filter(None, [field("format_profile"), field("commercial_name"),
                                     field("format_commercial_if_any"), field("format_additionalfeatures")]))
    return _audio_track(field("format"), profile, field("channel_s"), field("channel_layout"),
                        field("language"), str(field("default")).lower() in ("yes", "1", "true"), field("title"))


def _ff_audio(stream):
    tags = stream.get("tags") or {}
    flags = stream.get("disposition") or {}
    return _audio_track(stream.get("codec_name"), stream.get("profile") or "", stream.get("channels"),
                        stream.get("channel_layout"), tags.get("language"), flags.get("default"),
                        tags.get("title"), flags.get("comment") or flags.get("visual_impaired"))


def _audio_fields(tracks, engine):
    fields = dict(audio_tracks=tracks, audio_engine=engine, audio_codec_raw="", audio_profile="", audio_channels="")
    if tracks:
        _select_audio(fields, AUDIO_POLICIES[0], "")
    return fields


def _language(code):
    code = code.lower().strip().split("-")[0]
    if code == "cmn":
        return "zho"
    try:
        lang = Language.fromalpha2(code) if len(code) == 2 else Language.fromalpha3b(code)
        return lang.alpha3
    except LanguageReverseError:
        return code



def _select_audio(fields, policy, language):
    tracks = fields["audio_tracks"]

    def priority(track):
        codec, atmos = _codec(track["audio_codec_raw"], track["audio_profile"])
        preferred = ((policy == "默认音轨优先" and track["default"]) or
                     (policy == "指定语言优先" and _language(language) == _language(track["language"])))
        return (not track["auxiliary"], preferred, codec in LOSSLESS, atmos or codec == "DTS-X",
                track["count"], codec in {"DDP", "DTS-HD HRA"}, track["default"])

    chosen = tracks[0] if policy == "第一条音轨" else max(tracks, key=priority)
    fields["audio_index"] = tracks.index(chosen)
    for key in ("audio_codec_raw", "audio_profile", "audio_channels"):
        fields[key] = chosen[key]


def audio_details(fields):
    for index, track in enumerate(fields.get("audio_tracks", [])):
        raw, profile = track["audio_codec_raw"], track["audio_profile"]
        result = fmt_audio_codec(raw, profile, track["audio_channels"])
        flags = (" 默认" if track["default"] else "") + (" 辅助" if track["auxiliary"] else "")
        if index == fields["audio_index"]:
            flags += " 已选"
        yield f'{fields["audio_engine"]} 音轨 #{index+1} [{track["language"]}{flags}] {raw} {profile} → {result}'


SOURCE_CHOICES = ("BluRay", "BluRay REMUX", "Ultra HD BluRay", "Ultra HD BluRay REMUX",
                  "WEB-DL", "WEBRip", "BDRip", "UHD", "HDTV")


def source_label(text):
    tokens = re.sub(r"[\W_]+", " ", text or "").upper().strip()
    for pattern, label in ((r"WEB ?RIP", "WEBRip"), (r"WEB ?DL", "WEB-DL"),
                           (r"B[DR] ?RIP", "BDRip"), (r"HDTV", "HDTV")):
        if re.search(rf"\b{pattern}\b", tokens):
            return label
    uhd = re.search(r"\b(?:UHD|ULTRA HD)\b", tokens)
    remux = re.search(r"\b(?:BD ?)?REMUX\b", tokens)
    if remux or re.search(r"\bBLU ?RAY\b", tokens):
        return ("Ultra HD BluRay" if uhd else "BluRay") + (" REMUX" if remux else "")
    return "UHD" if uhd else ""


def resolve_source(parsed, probed, path):
    if override := parsed.get("source_override"):
        return override, "手动指定"
    file = Path(path)
    label = source_label(file.stem) or fmt_resource_type(parsed.get("filename_source", parsed.get("source")))
    basis = "文件名"
    if not label:
        for title in probed.get("source_titles", []):
            if label := source_label(title):
                basis = "文件内嵌标题"
                break
    if not label:
        folder = file.parent
        if re.fullmatch(r"Season\s*\d+|第\d+季", folder.name, re.I):
            folder = folder.parent
        label = source_label(folder.name)
        basis = "上级目录"
    if probed.get("bluray_video"):
        ultra = probed.get("resolution") == "2160p" or label.startswith("Ultra HD")
        disc = "Ultra HD BluRay" if ultra else "BluRay"
        if label == "BDRip":
            return label, f"{basis}标注 BDRip，视频轨来自蓝光"
        remux = label.endswith(" REMUX") or infer_blu_ray(probed, parsed) == "REMUX"
        reason = "视频轨含蓝光原盘来源标记"
        if label and "BluRay" not in label:
            reason += f"，覆盖{basis}的 {label}"
        return disc + (" REMUX" if remux else ""), reason
    if label in ("BluRay", "Ultra HD BluRay"):
        if infer_blu_ray(probed, parsed) == "REMUX":
            return label + " REMUX", f"{basis}标注蓝光，结合音轨和码率推断 REMUX"
    if label:
        return label, basis
    if parsed.get("release_type") == "REMUX":
        return "BluRay REMUX", "文件名含 REMUX"
    if probed.get("width") == 3840:
        return "", "画面为 UHD 分辨率，缺少蓝光或网络发行标记，可右键指定片源"
    if infer_blu_ray(probed) == "REMUX":
        return "", "高码率和音轨规格符合蓝光特征，缺少原盘标记，可右键确认片源"
    return "", "缺少片源标记，无法仅凭编码或分辨率确定来源，可右键编辑"


def apply_source(parsed, probed, path):
    parsed.setdefault("filename_source", parsed.get("source", ""))
    parsed.setdefault("filename_release", parsed.get("release_type", ""))
    original = dict(parsed, release_type=parsed["filename_release"])
    label, reason = resolve_source(original, probed, path)
    source = label.removesuffix(" REMUX")
    parsed["source"] = parsed["filename_source"] if fmt_resource_type(parsed["filename_source"]) == source else source
    parsed["release_type"] = "REMUX" if label.endswith(" REMUX") else ""
    parsed["source_reason"] = reason


def infer_blu_ray(probed, parsed=None):
    if (parsed or {}).get("release_type") == "REMUX":
        return "REMUX"
    if probed.get("bluray_video"):
        encoder = probed.get("video_encoder") or ""
        if re.search(r"x26[45]|lavc|nvenc|handbrake|quick ?sync|qsv", encoder, re.I):
            return "BluRay"
        return "REMUX"
    codec, _ = _codec(probed.get("audio_codec_raw"), probed.get("audio_profile"))
    bitrate = probed.get("video_bitrate") or probed.get("total_bitrate") or 0
    if codec not in LOSSLESS and codec not in {"DTS-X", "DTS-HD HRA"}:
        return ""
    res = probed.get("resolution")
    threshold = {"2160p": 40_000_000, "1080p": 20_000_000}.get(res, 12_000_000)
    return "REMUX" if bitrate >= threshold else "BluRay"


def fmt_fps(fps):
    return f"{round(fps)}fps" if fps else ""


def fmt_bit_depth(pix_fmt, bits):
    if bits:
        return f"{int(bits)}-bit"
    if not pix_fmt:
        return "8-bit"
    for b in ("12", "10"):
        if b in pix_fmt:
            return f"{int(b)}-bit"
    return "8-bit"


def _codec(raw, profile):
    raw = (raw or "").strip().lower()
    info = f"{raw} {profile or ''}".upper()
    if raw.startswith("dts"):
        if re.search(r"DTS[ :-]X\b|XLL X\b", info):
            return "DTS-X", False
        if re.search(r"\b(MA|MASTER AUDIO|XLL)\b", info):
            return "DTS-HD MA", False
        if re.search(r"\b(HRA|HIGH RESOLUTION|XBR)\b", info):
            return "DTS-HD HRA", False
    if raw.startswith("mlp fba") or "TRUEHD" in info:
        tag = "TrueHD"
    elif raw.startswith("pcm") or raw == "lpcm":
        tag = "LPCM"
    else:
        tag = {"ac-3": "AC3", "dd": "AC3", "dolby digital": "AC3", "eac3": "DDP",
               "e-ac-3": "DDP", "e-ac3": "DDP", "eac-3": "DDP", "dd+": "DDP",
               "dolby digital plus": "DDP", "opus": "Opus"}.get(raw, raw.upper())
    return tag, tag in {"TrueHD", "DDP"} and bool(re.search(r"\b(ATMOS|JOC)\b", info))


def fmt_audio_codec(raw, profile, channels):
    tag, atmos = _codec(raw, profile)
    if not tag:
        return ""
    return " ".join(filter(None, [tag, channels, "Atmos" if atmos else ""]))


def build_fields(parsed, probed, title_cn, tmdbid=None, file_ext=".mkv", original_name=""):
    return {
        "title": title_cn,
        "year": parsed.get("year") or "",
        "season_episode": fmt_season_episode(parsed.get("season"), parsed.get("episode")),
        "videoFormat": probed.get("resolution", ""),
        "resourceType": fmt_resource_type(parsed.get("source")),
        "effect": fmt_effect(probed.get("hdr")),
        "region": parsed.get("region") or "",
        "production_country": parsed.get("production_country") or "",
        "release_type": parsed.get("release_type") or ("REMUX" if str(parsed.get("source")).lower() == "remux" else ""),
        "edition": " ".join(map(str, parsed['edition'])) if isinstance(parsed.get('edition'), list) else parsed.get('edition') or "",
        "dolby_vision": "DV" if "DV" in (probed.get("hdr") or "").upper().split(".") else "",
        "dynamic_range": {"DV.HDR": "HDR", "DV": ""}.get(probed.get("hdr"), probed.get("hdr") or ""),
        "videoCodec": fmt_video_codec(probed.get("video_codec_raw"), original_name),
        "bit_depth": fmt_bit_depth(probed.get("pix_fmt"), probed.get("bits_per_raw_sample")),
        "fps": fmt_fps(probed.get("frame_rate")),
        "audioCodec": fmt_audio_codec(probed.get("audio_codec_raw"), probed.get("audio_profile"), probed.get("audio_channels")),
        "releaseGroup": parsed.get("release_group") or "",
        "fileExt": file_ext,
        "tmdbid": tmdbid or parsed.get("tmdbid") or "",
    }


def render(tpl, fields):
    out = tpl.format_map(defaultdict(str, fields))
    out = re.sub(r"\.{2,}", ".", out)
    out = re.sub(r" {2,}", " ", out)
    return out.strip(" .-")


TEMPLATE_ALIASES = {
    'Title_CN': 'title_cn', 'zh_title': 'title_cn', 'Title_EN': 'title_en', 'en_title': 'title_en',
    'Year': 'year', 'Season': 'season', 'Episode': 'episode',
    'Resolution': 'videoFormat', 'resolution': 'videoFormat',
    'Source': 'resourceType', 'source': 'resourceType', 'Video_Codec': 'videoCodec',
    'codec': 'videoCodec', 'HDR': 'effect', 'hdr': 'effect',
    'Audio_Codec': 'audioCodec', 'Audio': 'audioCodec', 'audio': 'audioCodec',
    'Channels': 'channels', 'Group': 'releaseGroup', 'ext': 'fileExt',
}
TEMPLATE_FIELDS = set(TEMPLATE_ALIASES) | set(TEMPLATE_ALIASES.values()) | {
    'title', 'season_episode', 'bit_depth', 'fps', 'tmdbid', 'year_tag', 'tmdb_tag',
    'region', 'production_country', 'release_type', 'edition', 'dolby_vision', 'dynamic_range',
}


def template_tags(template):
    fields = set()
    if not template.strip():
        raise ValueError('命名模板不能为空')
    for _, tag, spec, conversion in Formatter().parse(template):
        if tag is not None:
            if tag not in TEMPLATE_FIELDS or spec or conversion:
                raise ValueError(f'不支持的模板占位符：{{{tag}}}')
            fields.add(TEMPLATE_ALIASES.get(tag, tag))
    return fields


def render_filename(template, fields, extension, group_override=''):
    tags = template_tags(template)
    values = dict(fields)
    values['fileExt'] = extension
    if group_override:
        values['releaseGroup'] = group_override
    values = naming_values(values)
    # A group separator is optional when the group itself is absent.
    if not values.get('releaseGroup'):
        template = re.sub(r'[-_. ]\{(?:Group|releaseGroup)\}', '', template)
    name = template.format_map(defaultdict(str, values))
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name)
    name = re.sub(r'\s*\.+\s*', '.', name).strip(' .-')
    stem = name[:-len(extension)].rstrip(' .-') if extension and name.lower().endswith(extension.lower()) else name
    if not stem:
        raise ValueError('模板没有生成有效文件名')
    if group_override and 'releaseGroup' not in tags:
        stem += '-' + re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', group_override)
    if re.fullmatch(r'(?i)(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])', stem.split('.')[0].rstrip()):
        stem = '_' + stem
    return stem + extension


FOLDER_TEMPLATES = {
    '片名 (年份) {tmdb-ID}': '{title}{year_tag}{tmdb_tag}',
    '片名 (年份)': '{title}{year_tag}',
    '仅片名': '{title}',
}
DEFAULT_FOLDER_TEMPLATE = next(iter(FOLDER_TEMPLATES.values()))
SYMEDIA_115 = {
    'movie': '{en_title}.{year}.{production_country}.{videoFormat}.{source}.{release_type}.{edition}.{dolby_vision}.{dynamic_range}.{videoCodec}.{audioCodec}-{releaseGroup}{fileExt}',
    'tv': '{en_title}.{year}.{season_episode}.{videoFormat}.{resourceType}.{effect}.{videoCodec}.{audioCodec}-{releaseGroup}{fileExt}',
}
SYMEDIA_MOVIE_TAGS = ('production_country', 'release_type', 'edition', 'dolby_vision', 'dynamic_range')
DEFAULT_SEASON_TEMPLATE = 'Season {season:02d}'
FOLDER_FIELDS = TEMPLATE_FIELDS - {'ext', 'fileExt'}
SHARED_TAGS = ('title', 'Title_CN', 'Title_EN', 'Year', 'region', 'Season', 'Episode', 'season_episode',
               'Resolution', 'Source', 'Video_Codec', 'HDR', 'bit_depth', 'fps', 'release_type',
               'Audio_Codec', 'Audio', 'Channels', 'Group', 'tmdbid', 'year_tag', 'tmdb_tag')


def naming_values(fields):
    values = dict(fields)
    values.setdefault('title', values.get('title_cn', ''))
    values.setdefault('title_cn', values.get('title', ''))
    values.setdefault('title_en', values.get('en_title') or values['title_cn'])
    year, tmdbid = values.get('year'), values.get('tmdbid')
    values['year_tag'] = f' ({year})' if re.fullmatch(r'[0-9]{4}', str(year)) else ''
    values['tmdb_tag'] = f' {{tmdb-{tmdbid}}}' if re.fullmatch(r'[1-9][0-9]*', str(tmdbid)) else ''
    values.update({alias: values.get(key, '') for alias, key in TEMPLATE_ALIASES.items()})
    return values


def render_directory(template, values, allowed):
    for _, tag, spec, conversion in Formatter().parse(template):
        if tag is not None and (tag not in allowed or conversion or (spec and (tag, spec) != ('season', '02d'))):
            raise ValueError(f'不支持的目录模板占位符：{{{tag}}}')
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', template.format_map(values)).strip(' .')
    if not name:
        raise ValueError('目录模板未生成有效名称')
    if re.fullmatch(r'(?i)(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])', name.split('.')[0].rstrip()):
        name = '_' + name
    return name


def archive_tag(source):
    for parent in (Path(source).parent, Path(source).parent.parent):
        match = re.search(r'\{tmdb-([1-9][0-9]*)\}$', parent.name, re.I)
        if match:
            return parent, int(match[1])
    return None, None


def remap_archive_path(path, old, new):
    return new / path.relative_to(old) if path.is_relative_to(old) else path


def _matching_archive_sibling(show_root, tmdbid, name=''):
    try:
        siblings = [p for p in show_root.parent.iterdir()
                    if p.is_dir() and not p.is_symlink() and not p.is_junction()]
    except OSError:
        return None
    if tmdbid:
        for p in siblings:
            m = re.search(r'\{tmdb-([1-9][0-9]*)\}$', p.name, re.I)
            if m and m.group(1) == tmdbid:
                return p
    for p in siblings:
        if name and os.path.normcase(p.name) == os.path.normcase(name):
            return p
    return None


def media_folder(source, title, year=None, tmdbid=None, *, template=DEFAULT_FOLDER_TEMPLATE,
                 title_cn='', title_en='', season=None, season_template=DEFAULT_SEASON_TEMPLATE, fields=None, repair=None, retitle=False):
    source = Path(source)
    title = str(title or source.stem)
    year = str(year) if re.fullmatch(r'[0-9]{4}', str(year)) else ''
    tmdbid = str(tmdbid) if re.fullmatch(r'[1-9][0-9]*', str(tmdbid)) else ''
    values = dict(fields or {}, title=title, title_cn=title_cn or title, title_en=title_en or title,
                  year=year, tmdbid=tmdbid)
    values.setdefault('season', fmt_episode_part('S', season))
    name = render_directory(template, defaultdict(str, naming_values(values)), FOLDER_FIELDS)
    matching = next((parent for parent in source.parents
                     if os.path.normcase(parent.name) == os.path.normcase(name)), None)
    tagged, existing_id = archive_tag(source)
    same_id = tagged is not None and str(existing_id) == tmdbid
    season_parent = None
    if season is not None and source.parent != source.parent.parent:
        m = re.fullmatch(r'(?:Season\s*0*([0-9]+)|第0*([0-9]+)季|S0*([0-9]+))', source.parent.name, re.I)
        if m and int(next(x for x in m.groups() if x is not None)) == season:
            season_parent = source.parent.parent
    if not same_id and season_parent is not None:
        sibling = _matching_archive_sibling(season_parent, tmdbid, name)
        if sibling is not None:
            tagged, same_id = sibling, True
    root = matching or source.parent / name
    if same_id:
        root = tagged
        if repair is not None and re.fullmatch(r'(?:\([0-9]{4}\)\s*)?\{tmdb-[0-9]+\}', tagged.name, re.I):
            prefix = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', title).strip(' .') or '未命名'
            root = tagged.with_name(f'{prefix} {tagged.name}')
            repair.update(old=str(tagged), new=str(root))
        elif retitle and repair is not None and os.path.normcase(tagged.name) != os.path.normcase(name):
            root = tagged.with_name(name)
            repair.update(old=str(tagged), new=str(root), retitle=True)
    if season is None:
        return remap_archive_path(source.parent, tagged, root) if same_id else source.parent if matching else root
    season_name = render_directory(season_template, {'season': season}, {'season'})
    if same_id:
        if source.parent.parent == tagged:
            current_season = re.fullmatch(r'(?:Season\s*0*([0-9]+)|第0*([0-9]+)季|S0*([0-9]+))', source.parent.name, re.I)
            if source.parent.name == season_name or (current_season and int(next(x for x in current_season.groups() if x is not None)) == season):
                return root / source.parent.name
        candidates = [p for p in tagged.iterdir() if p.is_dir() and re.fullmatch(r'Season\s*0*' + str(season), p.name, re.I)] if tagged.is_dir() else []
        if len(candidates) == 1 and not (tagged / season_name).exists():
            season_name = candidates[0].name
    elif season_parent is not None:
        root = season_parent.with_name(name)
        if repair is not None and os.path.normcase(season_parent.name) != os.path.normcase(name):
            repair.update(old=str(season_parent), new=str(root))
    return root / season_name


def directory_identity(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or not info.st_ino
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        return None
    return [info.st_dev, info.st_ino, getattr(info, 'st_birthtime_ns', None)]


def prepare_archive_directory(source, destination, created_dirs):
    shared = Path(os.path.commonpath((source.parent, destination)))
    current = shared
    for name in destination.relative_to(shared).parts:
        current = current / name
        if current.is_symlink() or getattr(current, 'is_junction', lambda: False)():
            raise OSError(f'目标文件夹是链接或目录联接：{current}')
        if current.is_dir():
            continue
        try:
            current.mkdir()
        except (FileExistsError, PermissionError):
            if not current.is_dir() or current.is_symlink() or current.is_junction():
                raise
        else:
            identity = directory_identity(current)
            if identity is not None:
                created_dirs.append({'path': str(current), 'identity': identity})


def cleanup_archive_directories(records, report, moves=()):
    candidates = []
    for record in records:
        if not isinstance(record, dict) or not isinstance(record.get('path'), str):
            continue
        path = Path(record['path'])
        if not path.is_absolute() or '..' in path.parts or path == path.parent:
            continue
        for old, new in moves:
            if path.is_relative_to(old):
                path = remap_archive_path(path, old, new)
                break
        candidates.append((path, record.get('identity')))
    for path, expected in sorted(candidates, key=lambda item: len(item[0].parts), reverse=True):
        try:
            identity = directory_identity(path)
            if identity is None or identity != expected:
                continue
            if any(parent.is_symlink() or parent.is_junction() for parent in path.parents):
                continue
            if next(path.iterdir(), None) is not None:
                continue
            path.rmdir()  # Never remove contents, even if something arrived after the check.
        except FileNotFoundError:
            continue
        except OSError as exc:
            report('WARNING', f'保留归档目录：{path}；{exc}')
        else:
            report('INFO', f'已清理空归档目录：{path}')


def batch_conflicts(plan, *, canceled=None, check_disk=True):
    targets, sources = defaultdict(list), defaultdict(list)
    reasons = defaultdict(set)
    for i, item in enumerate(plan):
        if canceled and canceled():
            return {}
        if 'error' in item or item.get('naming_error'):
            continue
        for row in (item, *item.get('subs', ())):
            old, new = (os.path.normcase(os.path.abspath(row[key])) for key in ('old', 'new'))
            sources[old].append(i)
            targets[new].append(i)
            if check_disk and row is item and old != new and os.path.lexists(row['new']):
                reasons[i].add(f"目标文件已存在：{Path(row['new']).name}")
    for mapping, label in ((targets, '同批目标重名'), (sources, '同批重复使用源文件')):
        for path, indexes in mapping.items():
            if len(indexes) > 1:
                for i in indexes:
                    reasons[i].add(f'{label}：{Path(path).name}')
    return {i: '；'.join(sorted(messages)) for i, messages in reasons.items()}


def _load_cache():
    try:
        if CACHE_PATH.exists():
            return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


def _save_cache(cache):
    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        CACHE_PATH.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def tmdb_search_multi(token, query, language="zh-CN", retries=3):
    global CACHE_ENABLED, CACHE_HOURS
    if CACHE_ENABLED:
        cache = _load_cache()
        key = f"{query}|{language}"
        entry = cache.get(key)
        if entry and time.time() - entry.get("ts", 0) < CACHE_HOURS * 3600:
            return entry.get("results", [])
    last_err = None
    for i in range(retries):
        try:
            r = requests.get(f"{BASE}/search/multi",
                             params={"api_key": token, "query": query,
                                     "language": language, "include_adult": "false"},
                             timeout=15)
            r.raise_for_status()
            results = r.json().get("results", [])
            if CACHE_ENABLED:
                cache = _load_cache()
                cache[f"{query}|{language}"] = {"ts": time.time(), "results": results}
                _save_cache(cache)
            return results
        except Exception as e:
            last_err = e
            time.sleep(0.5 * (i + 1))
    raise last_err


def tmdb_get_details(token, tmdbid, media_type, language="zh-CN"):
    r = requests.get(f"{BASE}/{media_type}/{tmdbid}",
                     params={"api_key": token, "language": language}, timeout=15)
    r.raise_for_status()
    d = r.json()
    return {
        "tmdbid": tmdbid,
        "media_type": media_type,
        "title_cn": d.get("title") or d.get("name") or "",
        "original_title": d.get("original_title") or d.get("original_name") or "",
        "year": (d.get("release_date") or d.get("first_air_date") or "")[:4],
        "networks": [n.get("name") for n in d.get("networks", []) or []],
    }


def _year_of(item):
    return (item.get("release_date") or item.get("first_air_date") or "")[:4]


def pick_best(results, media_type=None, year=None):
    pool = []
    for r in results:
        mt = r.get("media_type")
        if mt not in ("movie", "tv"):
            continue
        if media_type and mt != media_type:
            continue
        pool.append({
            "tmdbid": r.get("id"),
            "media_type": mt,
            "title_cn": r.get("title") or r.get("name") or "",
            "original_title": r.get("original_title") or r.get("original_name") or "",
            "year": _year_of(r),
        })
    if year:
        exact = [x for x in pool if x["year"] == str(year)]
        if exact:
            return {"status": "matched", "pick": exact[0], "candidates": exact[:5]}
    return {"status": "manual" if pool else "not_found", "candidates": pool[:5]}


def use_archive_id(video, parsed):
    _, tmdbid = archive_tag(video)
    if tmdbid and not parsed.get('lock'):
        parsed['archive_tmdbid'] = tmdbid


def _use_existing_show(video, parsed, cache):
    """Loose episodes beside an already archived show can reuse its identity."""
    title = str(parsed.get("title") or "").strip()
    season = parsed.get("season")
    if (not title or title.casefold() != video.parent.name.casefold()
            or not isinstance(season, int) or parsed.get("episode") is None
            or parsed.get("lock") or parsed.get("archive_tmdbid")):
        return
    year = parsed.get("year")
    key = (video.parent, season, year)
    if key not in cache:
        pattern = re.compile(re.escape(title) + r" \((\d{4})\) \{tmdb-([1-9]\d*)\}", re.I)
        candidates = []
        cache[key] = None
        try:
            for child in video.parent.iterdir():
                match = pattern.fullmatch(child.name)
                if not match or (year and str(year) != match[1]):
                    continue
                if child.is_dir() and not child.is_symlink() and not child.is_junction():
                    candidates.append((child, int(match[1]), int(match[2])))
            if len(candidates) == 1:
                folder, archive_year, archive_id = candidates[0]
                seasons = [p for p in folder.iterdir() if re.fullmatch(r"Season\s*0*" + str(season), p.name, re.I)
                           and p.is_dir() and not p.is_symlink() and not p.is_junction()]
                if len(seasons) == 1:
                    cache[key] = (seasons[0], archive_year, archive_id)
        except OSError:
            return
    if existing := cache[key]:
        folder, archive_year, archive_id = existing
        parsed.update(archive_tmdbid=archive_id, year=archive_year, existing_season=str(folder))


def resolve_title_cn(token, parsed):
    lock = parsed.get("lock") or {"tmdbid": parsed.get("archive_tmdbid")}
    if lock.get("tmdbid"):
        media_type = lock.get("type") or ("movie" if parsed.get("type") == "movie" else "tv")
        try:
            return {"status": "matched", "pick": tmdb_get_details(token, lock["tmdbid"], media_type)}
        except Exception as e:
            return {"status": "error", "error": str(e)}
    query = (parsed.get("title") or "").strip()
    if not query:
        return {"status": "not_found", "candidates": []}
    want = None
    if parsed.get("type") == "movie":
        want = "movie"
    elif parsed.get("type") == "episode":
        want = "tv"
    try:
        results = tmdb_search_multi(token, query)
    except Exception as e:
        return {"status": "error", "error": str(e)}
    return pick_best(results, media_type=want, year=parsed.get("year"))


def _mediainfo_cli_tracks(path, executable):
    exe = Path(executable).resolve()
    if not exe.is_file():
        raise RuntimeError(f"找不到指定的 MediaInfo：{exe}")
    try:
        result = subprocess.run([str(exe), "--Output=JSON", str(Path(path).absolute())],
                                capture_output=True, encoding="utf-8-sig", errors="replace", timeout=60,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        result.check_returncode()
        tracks = json.loads(result.stdout)["media"]["track"]
        if not isinstance(tracks, list):
            raise ValueError("track is not a list")
        return [SimpleNamespace(track_type=row.get("@type"), width=row.get("Width"),
                                height=row.get("Height"), format=row.get("Format"),
                                frame_rate=row.get("FrameRate"), channel_s=row.get("Channels"),
                                hdr_format=row.get("HDR_Format"),
                                transfer_characteristics=row.get("transfer_characteristics"),
                                bits_per_raw_sample=row.get("BitDepth"),
                                color_space=row.get("ColorSpace"), bit_rate=row.get("BitRate"),
                                overall_bit_rate=row.get("OverallBitRate"),
                                movie_name=row.get("Movie"), original_file_name=row.get("OriginalFileName"),
                                original_source_medium=row.get("OriginalSourceMedium"),
                                writing_library=row.get("Encoded_Library"),
                                commercial_name=row.get("Format_Commercial_IfAny") or row.get("CommercialName"),
                                format_additionalfeatures=row.get("Format_AdditionalFeatures"),
                                channel_layout=row.get("ChannelLayout"), language=row.get("Language"),
                                default=row.get("Default"), title=row.get("Title"),
                                format_profile=row.get("Format_Profile")) for row in tracks]
    except (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise RuntimeError(f"MediaInfo 命令行调用失败：{exe}。请选择支持 --Output=JSON 的 CLI 版，或选 DLL。原因：{exc}") from exc


def _quick_mkv_complete(info):
    # Minimal parsing can miss DTS extensions, Atmos or HDR metadata.
    if (not info["width"] or not info["height"] or not info["frame_rate"]
            or not info["bits_per_raw_sample"] or info["video_codec_raw"] != "avc"
            or not info["audio_tracks"]):
        return False
    for track in info["audio_tracks"]:
        codec, atmos = _codec(track["audio_codec_raw"], track["audio_profile"])
        if not track["audio_channels"] or codec in {"", "DTS"}:
            return False
        if codec in {"TrueHD", "DDP"} and not atmos:
            return False
    return True


def probe_mediainfo(path, mediainfo_path=None, *, quick=False):
    if mediainfo_path and Path(mediainfo_path).suffix.lower() == ".exe":
        tracks = _mediainfo_cli_tracks(path, mediainfo_path)
    else:
        from pymediainfo import MediaInfo
        if quick and Path(path).suffix.lower() == ".mkv":
            try:
                with open(path, "rb") as stream:
                    info = _normalize_mediainfo(MediaInfo.parse(stream, library_file=mediainfo_path, parse_speed=0).tracks)
                if _quick_mkv_complete(info):
                    info["audio_engine"] = "MediaInfo 快读"
                    return info
            except (OSError, RuntimeError, ValueError, TypeError, AttributeError):
                pass  # Retry through the standard path before falling back to ffprobe.
        tracks = MediaInfo.parse(path, library_file=mediainfo_path).tracks
    return _normalize_mediainfo(tracks)


def _normalize_mediainfo(tracks):
    video = next((t for t in tracks if t.track_type == "Video"), None)
    general = next((t for t in tracks if t.track_type == "General"), None)
    if video is None:
        raise RuntimeError("no video stream (MediaInfo)")
    width = int(video.width or 0)
    hdr_format = getattr(video, "hdr_format", "") or ""
    if "Dolby Vision" in hdr_format:
        hdr = "DV"
    elif "HDR10+" in hdr_format:
        hdr = "HDR10+"
    elif "HDR" in hdr_format:
        hdr = "HDR"
    elif "HLG" in (getattr(video, "transfer_characteristics", "") or ""):
        hdr = "HLG"
    else:
        hdr = "SDR"
    bits = getattr(video, "bit_depth", None) or getattr(video, "bits_per_raw_sample", None)
    return {
        "resolution": "2160p" if width >= 3000 else "1080p" if width >= 1400 else "720p" if width >= 900 else "480p" if width >= 640 else f"{width}p",
        "width": width,
        "height": int(video.height or 0),
        "hdr": hdr,
        "video_codec_raw": (video.format or "").lower(),
        "frame_rate": float(video.frame_rate) if getattr(video, "frame_rate", None) else None,
        **_audio_fields([_mi_audio(t) for t in tracks if t.track_type == "Audio"], "MediaInfo"),
        "pix_fmt": getattr(video, "color_space", "") or "",
        "bits_per_raw_sample": bits,
        "source_titles": [getattr(general, "movie_name", None), getattr(general, "title", None),
                          getattr(video, "title", None), getattr(general, "original_file_name", None)],
        "bluray_video": str(getattr(video, "original_source_medium", "")).lower() in {"blu-ray", "ultra hd blu-ray"},
        "video_encoder": getattr(video, "writing_library", "") or getattr(video, "encoded_library", ""),
        "video_bitrate": int(video.bit_rate or 0) or None,
        "total_bitrate": int(general.overall_bit_rate or 0) if general else None,
    }


def probe_any(path, engine="ffprobe", mediainfo_path=None, ffprobe_path=None, *, quick=False):
    if engine == "mediainfo":
        if mediainfo_path:
            return probe_mediainfo(path, mediainfo_path, quick=quick)
        try:
            return probe_mediainfo(path, quick=quick)
        except Exception:
            pass
    return probe(path, ffprobe_path)


@lru_cache(maxsize=512)
def _cached_probe(path, engine, mediainfo_path, ffprobe_path, quick, signature):
    return probe_any(path, engine, mediainfo_path, ffprobe_path, quick=quick)


def _preview_probe(video, engine, mediainfo_path, ffprobe_path, quick):
    try:
        stat = video.stat()
    except OSError:
        return probe_any(str(video), engine, mediainfo_path, ffprobe_path, quick=quick)
    signature = (stat.st_size, stat.st_mtime_ns, stat.st_ino, stat.st_dev)
    # Selection changes only the top-level fields. Keep cached tracks policy-independent.
    return _cached_probe(str(video.absolute()), engine, mediainfo_path, ffprobe_path, quick, signature).copy()


def iter_videos(root, subtitle_dirs=None, canceled=None):
    for dirpath, _, files in os.walk(root):
        if canceled and canceled():
            return
        if subtitle_dirs is not None:
            subtitle_dirs[Path(dirpath)] = [Path(dirpath) / f for f in files if Path(f).suffix.lower() in SUB_EXTS]
        for f in files:
            p = Path(dirpath) / f
            if p.suffix.lower() in VIDEO_EXTS:
                yield p


def find_subtitles(video: Path):
    return [p for p in video.parent.iterdir()
            if p.suffix.lower() in SUB_EXTS and p.name.startswith(video.stem + ".")]


def plan_renames(root, rules_path=None, options_path=None, token=None, title_overrides=None,
                 engine="ffprobe", mediainfo_path=None, ffprobe_path=None, *, files=None, progress=None, canceled=None,
                 audio_policy="最高音质优先", audio_language="", quick=False, cache_probes=False):
    rules, cfg = load_recognition(rules_path, options_path)
    plan, matches, subtitle_dirs = [], {}, {}
    existing_shows = {}
    videos = [Path(p) for p in files] if files is not None else sorted(iter_videos(root, subtitle_dirs, canceled))
    for index, video in enumerate(videos):
        if canceled and canceled():
            break
        if progress:
            progress(index + 1, len(videos), video.name)
        try:
            parsed = parse_one(video.name, rules, cfg)
            use_archive_id(video, parsed)
            if parsed.get('part_filename'):
                label = video.parent.name
                if re.fullmatch(r'(?:Season\s*\d+|第\d+季)', label, re.I):
                    label = video.parent.parent.name
                bracket = re.match(r'^【([^】]+)】', label)
                parsed['title'] = (bracket[1] if bracket else re.sub(r'\s*\{tmdb-\d+\}$', '', label)).strip()
            _use_existing_show(video, parsed, existing_shows)
            if cache_probes:
                probed = _preview_probe(video, engine, mediainfo_path, ffprobe_path, quick)
            else:
                probed = probe_any(str(video), engine, mediainfo_path, ffprobe_path, quick=quick)
            if probed.get("audio_tracks") and audio_policy != AUDIO_POLICIES[0]:
                _select_audio(probed, audio_policy, audio_language)
            title_cn, title_en, tmdbid, status = "", "", None, "no_token"
            if token:
                lock = parsed.get('lock') or {}
                key = (lock.get('tmdbid') or parsed.get('archive_tmdbid'), lock.get('type') or parsed.get('type'),
                       parsed.get('title'), parsed.get('year'))
                if key not in matches:
                    matches[key] = resolve_title_cn(token, parsed)
                res = matches[key]
                if res.get("status") == "matched":
                    title_cn = res["pick"]["title_cn"]
                    title_en = res["pick"].get("original_title", "")
                    tmdbid = res["pick"]["tmdbid"]
                    parsed["matched_type"] = res["pick"].get("media_type")
                    parsed["tmdb_year"] = res["pick"].get("year")
                    status = "matched"
                elif res.get("status") == "manual":
                    status = "manual"
                    title_cn = parsed.get("title") or video.stem
                    if title_overrides and video.stem in title_overrides:
                        title_cn, tmdbid = title_overrides[video.stem]
                        status = "override"
                else:
                    status = res.get("status") or "not_found"
                    if res.get("status") == "error":
                        status = f"error: {res.get('error')}"
                    title_cn = parsed.get("title") or video.stem
            else:
                if title_overrides and video.stem in title_overrides:
                    title_cn, tmdbid = title_overrides[video.stem]
                    status = "override"
                else:
                    title_cn = parsed.get("title") or video.stem
            apply_source(parsed, probed, video)
            fields = build_fields(parsed, probed, title_cn, tmdbid, video.suffix.lower(), video.name)
            new_name = render(FILE_TPL, fields)
            new_video = video.with_name(new_name)
            subs = []
            if video.parent not in subtitle_dirs:
                with os.scandir(video.parent) as entries:
                    subtitle_dirs[video.parent] = [Path(entry.path) for entry in entries
                                                   if Path(entry.name).suffix.lower() in SUB_EXTS and entry.is_file()]
            for s in subtitle_dirs[video.parent]:
                if not s.name.startswith(video.stem + '.'):
                    continue
                suffix = s.name[len(video.stem):]
                subs.append({"old": str(s), "new": str(new_video.with_name(Path(new_name).stem + suffix))})
            plan.append({"old": str(video), "new": str(new_video), "subs": subs,
                         "status": status, "title_cn": title_cn, "title_en": title_en, "tmdbid": tmdbid,
                         "parsed": parsed, "probed": probed})
        except Exception as e:
            plan.append({"old": str(video), "error": str(e)})
    return plan


def preview(plan):
    for item in plan:
        if "error" in item:
            print("SKIP", Path(item["old"]).name, "->", item["error"])
            continue
        print("RENAME", Path(item["old"]).name)
        print("    ->", Path(item["new"]).name, f"[{item['status']}]")
        for s in item["subs"]:
            print("    SUB", Path(s["old"]).name, "->", Path(s["new"]).name)


def read_history(log_path):
    path = Path(log_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []

    if isinstance(data, dict) and data.get("version") == 2:
        batches = data.get("batches")
    elif isinstance(data, dict) and isinstance(data.get("entries"), list):
        batches = [{"id": "legacy", "created": data.get("created", ""), "entries": data["entries"]}]
    else:
        raise ValueError(f"无法识别历史记录格式：{path}")
    if not isinstance(batches, list) or any(
        not isinstance(batch, dict) or not isinstance(batch.get("entries"), list)
        or any(not isinstance(row, dict) or not all(isinstance(row.get(k), str) for k in ("old", "new"))
               for row in batch["entries"])
        for batch in batches
    ):
        raise ValueError(f"历史记录结构不完整：{path}")
    return batches


def _history_temp(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    # A single exclusive create reports a denied directory without repeated name retries.
    return (path.parent / f".rename-history-{uuid4().hex}.tmp").open("x", encoding="utf-8")


def check_history_access(log_path):
    with _history_temp(Path(log_path)) as probe:
        temp = Path(probe.name)
    temp.unlink()


def _save_history(log_path, batches):
    path = Path(log_path)
    temp = None
    try:
        with _history_temp(path) as f:
            temp = Path(f.name)
            json.dump({"version": 2, "batches": batches}, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def redact_log(text):
    return re.sub(r"(?i)(api_key=)[^&\s\"']+", r"\1[REDACTED]", str(text))


def _report(level, message):
    print(f"[{level}] {redact_log(message)}")


def _rename_file(old, new):
    try:
        old.rename(new)
        return
    except OSError as exc:
        if (getattr(exc, "winerror", None) != 50 or old.parent == new.parent
                or old.name == new.name or old.drive != new.drive or not old.is_file()):
            raise
    # Some cloud mounts reject a combined move + rename. Keep both steps on the mount.
    staged = old.with_name(new.name)
    if os.path.lexists(staged) or os.path.lexists(new):
        raise FileExistsError(f"分步改名发生冲突：{staged} 或 {new}")
    old.rename(staged)
    try:
        if os.path.lexists(new):
            raise FileExistsError(new)
        staged.rename(new)
    except OSError as move_error:
        if os.path.lexists(new) and not os.path.lexists(staged):
            raise OSError(f"移动结果待核对：{new}；{move_error}") from move_error
        try:
            if os.path.lexists(old):
                raise FileExistsError(old)
            staged.rename(old)
        except OSError as rollback_error:
            raise OSError(f"移动失败：{move_error}；回退失败：{rollback_error}；请检查 {staged}") from rollback_error
        raise


def _change_path(old, new, kind, action, report, counts):
    label = f"{action} {kind}：{old} → {new}"
    try:
        if not old.exists():
            report("WARNING", f"{label}；跳过：源文件不存在")
            counts["skipped"] += 1
            return False
        if str(old) == str(new) or os.path.lexists(new):
            reason = "文件名未变" if str(old) == str(new) else "目标文件已存在"
            report("WARNING", f"{label}；跳过：{reason}")
            counts["skipped"] += 1
            return False
        if kind == "目录":
            old.rename(new)
        else:
            _rename_file(old, new)
    except PermissionError as exc:
        # Windows may refuse to rename a folder that another process has open (for example a File Explorer window).
        # Its children can still be moved: recreate the destination and move every child into it.
        if old.is_dir() and kind == "目录" and not os.path.lexists(new):
            moved = []
            try:
                new.mkdir()
                for child in list(old.iterdir()):
                    child.rename(new / child.name)
                    moved.append(child)
                try:
                    old.rmdir()
                except OSError:
                    pass
            except OSError as exc2:
                for child in moved:
                    try:
                        child.rename(old / child.name)
                    except OSError:
                        break
                try:
                    new.rmdir()
                except OSError:
                    pass
                counts["failed"] += 1
                report("ERROR", f"{label}；失败：{type(exc2).__name__}: {exc2}")
                return False
            counts["changed"] += 1
            report("INFO", f"{label}；成功（原目录被占用，已改为逐项移入）")
            return True
        counts["failed"] += 1
        report("ERROR", f"{label}；失败：{type(exc).__name__}: {exc}")
        return False
    except OSError as exc:
        counts["failed"] += 1
        report("ERROR", f"{label}；失败：{type(exc).__name__}: {exc}")
        return False
    counts["changed"] += 1
    report("INFO", f"{label}；成功")
    return True


def _finish_action(action, counts, started, report):
    counts["elapsed"] = time.perf_counter() - started
    level = "ERROR" if counts["failed"] else "WARNING" if counts["skipped"] else "INFO"
    report(level, f"{action}结束：成功 {counts['changed']}，跳过 {counts['skipped']}，"
                  f"失败 {counts['failed']}，耗时 {counts['elapsed']:.2f} 秒")
    return counts


def _persist_changes(log_path, batches, changed, report):
    try:
        _save_history(log_path, batches)
    except OSError:
        # Don't leave changes untracked if the history could not be saved.
        counts = {"changed": 0, "skipped": 0, "failed": 0}
        for old, new, kind in reversed(changed):
            _change_path(new, old, kind, "保存失败回退", report, counts)
        if counts["skipped"] or counts["failed"]:
            raise RuntimeError("历史记录保存失败，且部分文件无法回退；请查看日志中的完整路径")
        raise


def classify_media(parsed, *paths):
    aliases = {"movie": "movie", "tv": "tv", "episode": "tv"}
    for candidate in (parsed.get("matched_type"), (parsed.get("lock") or {}).get("type")):
        if candidate in aliases:
            return aliases[candidate]
    if any(parsed.get(k) is not None for k in ("season", "episode")):
        return "tv"
    if parsed.get("type") in aliases:
        return aliases[parsed["type"]]
    for path in paths:
        name = Path(path).name
        if re.search(r"(?i)(?:^|[\W_])(?:S\d{1,3}E\d{1,4}|E\d{1,4}|\d{1,2}x\d{1,3})(?=$|[\W_])", name):
            return "tv"
        if any(value is not None for value in chinese_fallback(name)):
            return "tv"
    return ""


def apply_plan(plan, log_path="rename_log.json", report=_report, *, progress=None):
    started = time.perf_counter()
    counts = {"changed": 0, "skipped": 0, "failed": 0}
    batch_id = uuid4().hex[:12]
    emit = lambda level, message: report(level, f"[{batch_id}] {message}")
    emit("INFO", f"开始重命名：{len(plan)} 个视频；历史：{Path(log_path).absolute()}")
    batches = read_history(log_path)
    entries, changed, created_dirs = [], [], []
    created = time.strftime("%Y-%m-%d %H:%M:%S")
    conflicts = batch_conflicts(plan)
    folder_moves = {}
    repairs = defaultdict(list)
    for i, item in enumerate(plan):
        if repair := item.get('folder_repair'):
            repairs[Path(repair['old']).absolute()].append((i, Path(repair['new']).absolute()))
    for root, group in repairs.items():
        targets = {target for _, target in group}
        indexes = {i for i, item in enumerate(plan) if Path(item['old']).absolute().is_relative_to(root)}
        target = group[0][1]
        reason = None
        if (len(targets) != 1 or indexes != {i for i, _ in group}
                or sum(any(t == target for _, t in rows) for rows in repairs.values()) != 1
                or any(i in conflicts or plan[i].get('error') or plan[i].get('naming_error') for i in indexes)):
            reason = '同目录存在不一致的识别结果或命名冲突'
        elif root.parent != target.parent or not root.is_dir() or root.is_symlink() or root.is_junction():
            reason = '无法安全补全目录'
        elif os.path.lexists(target):
            reason = f'目录已存在，不合并：{target}'
        else:
            def scan_error(exc):
                raise exc

            try:
                selected = {Path(plan[i]['old']).absolute() for i in indexes}
                for folder_path, folders, files in os.walk(root, onerror=scan_error):
                    base = Path(folder_path)
                    if any((base / n).is_symlink() or (base / n).is_junction() for n in folders):
                        reason = '目录包含链接或目录联接，未执行补全'
                        break
                    if any(base / n not in selected for n in files if Path(n).suffix.lower() in VIDEO_EXTS):
                        reason = '补全目录名需要选中整个影视文件夹，请用「选择文件夹」导入'
                        break
            except OSError as exc:
                reason = f'无法检查目录内容：{exc}'
            for i in indexes if not reason else ():
                item = plan[i]
                for row in (item, *item.get('subs', ())):
                    src, dest = Path(row['old']).absolute(), Path(row['new']).absolute()
                    occupant = remap_archive_path(dest, target, root)
                    if src != occupant and os.path.lexists(occupant):
                        reason = f'目标文件已存在：{occupant}'
                        break
                if reason:
                    break
        if reason:
            for i in indexes:
                conflicts[i] = reason
        else:
            folder_moves[root] = target
    applied_folders = {}
    outcomes = []
    for i, item in enumerate(plan):
        if progress:
            progress(i + 1, len(plan), Path(item["old"]).name)
        outcome = {"old": item["old"], "new": item.get("new")}
        outcomes.append(outcome)
        if i in conflicts:
            outcome.update(state="已跳过", detail=conflicts[i])
            counts["skipped"] += 1 + len(item.get("subs", ()))
            emit("WARNING", f"跳过视频及字幕：{item['old']} → {item['new']}；{conflicts[i]}")
            continue
        if "error" in item:
            outcome.update(state="预览失败", detail=item["error"])
            counts["failed"] += 1
            emit("ERROR", f"视频未执行：{item['old']}；预览失败：{redact_log(item['error'])}")
            continue
        actual_source = Path(item['old']).absolute()
        if repair := item.get('folder_repair'):
            root = Path(repair['old']).absolute()
            target = folder_moves[root]
            if root not in applied_folders:
                if not _change_path(root, target, '目录', '补全', emit, counts):
                    for j, _ in repairs[root]:
                        if j != i:
                            conflicts[j] = '目录补全失败'
                    outcome.update(state='改名失败', detail='目录补全失败，详见日志')
                    continue
                applied_folders[root] = target
                changed.append((root, target, '目录'))
            actual_source = remap_archive_path(actual_source, root, target)
        if item.get('wrap_folder'):
            directory = Path(item['new']).absolute().parent
            try:
                if not actual_source.is_file():
                    raise FileNotFoundError(actual_source)
                prepare_archive_directory(actual_source, directory, created_dirs)
            except OSError as exc:
                reason = f'无法准备目标文件夹：{directory}；{exc}'
                outcome.update(state='改名失败', detail=reason)
                counts['failed'] += 1
                counts['skipped'] += len(item.get('subs', ()))
                emit('ERROR', reason)
                continue
        media_type = classify_media(item.get("parsed", {}), item["old"], item["new"])
        for index, row in enumerate([item, *item["subs"]]):
            kind = "视频" if index == 0 else "字幕"
            original, new = Path(row["old"]).absolute(), Path(row["new"]).absolute()
            old = remap_archive_path(original, root, target) if item.get('folder_repair') else original
            if old == new and old != original and old.is_file():
                entries.append({"old": str(original), "new": str(new), "kind": kind, "media_type": media_type,
                                "title": item.get("title_cn") or "", "created": created})
                if index == 0:
                    outcome.update(state="已改名", detail="已补全目录，文件名未变")
                continue
            before = counts["failed"]
            messages = []

            def report_row(level, message):
                messages.append(message)
                emit(level, message)

            if _change_path(old, new, kind, "重命名", report_row, counts):
                if index == 0:
                    outcome.update(state="已改名", detail="视频改名成功")
                entries.append({"old": str(original), "new": str(new), "kind": kind, "media_type": media_type,
                                "title": item.get("title_cn") or (item.get("parsed") or {}).get("title") or "",
                                "created": time.strftime("%Y-%m-%d %H:%M:%S")})
                changed.append((old, new, kind))
            elif index == 0:
                outcome.update(state="改名失败" if counts["failed"] > before else "已跳过",
                               detail=messages[-1])
                for sub in item["subs"]:
                    counts["skipped"] += 1
                    emit("WARNING", f"字幕跳过：{sub['old']} → {sub['new']}；关联视频未改名")
                break
            else:
                outcome.update(state="已改名 · 字幕未全改",
                               detail="视频已改名；部分字幕未改名，详见日志。")
    if entries or applied_folders:
        batches.append({"id": batch_id, "created": created, "entries": entries,
                        "folder_repairs": [{"old": str(old), "new": str(new)} for old, new in applied_folders.items()],
                        "created_dirs": created_dirs})
        _persist_changes(log_path, batches, changed, emit)
    counts["outcomes"] = outcomes
    return _finish_action("重命名", counts, started, emit)


def _find_undo_video(recorded, folder):
    if recorded.is_file() and not recorded.is_symlink():
        return recorded, None
    if folder is not None:
        found = None
        for candidate in folder.rglob('*'):
            if (os.path.normcase(candidate.name) == os.path.normcase(recorded.name)
                    and candidate.is_file() and not candidate.is_symlink()):
                if found is not None:
                    return None, f'找到多个同名文件：{recorded.name}'
                found = candidate
        if found is not None:
            return found, None
    return None, f'找不到文件：{recorded}'


def undo(log_path, report=_report, *, folder=None, progress=None):
    started = time.perf_counter()
    counts = {"changed": 0, "skipped": 0, "failed": 0, "outcomes": []}
    folder = Path(folder).absolute() if folder else None
    if folder is not None and not folder.is_dir():
        raise ValueError(f'撤销搜索目录不存在：{folder}')
    batches = read_history(log_path)
    def _belongs(b):
        if folder is None:
            return True
        for row in b.get('entries', []):
            if Path(row.get('old', '')).is_relative_to(folder) or Path(row.get('new', '')).is_relative_to(folder):
                return True
        return any(Path(row['old']).is_relative_to(folder) or Path(row['new']).is_relative_to(folder)
                   for row in b.get('folder_repairs', []))
    batch = next((b for b in reversed(batches) if not b.get('undo_closed')
                  and (b.get('folder_repairs') or any(not e.get('undone') for e in b['entries']))
                  and _belongs(b)), None)
    if batch is None:
        report("WARNING", "没有可撤销的重命名记录")
        return counts
    emit = lambda level, message: report(level, f"[{batch.get('id', 'legacy')}] {message}")
    emit("INFO", "开始撤销最近一批改名")
    changed = []
    stamp = time.strftime('%Y-%m-%d %H:%M:%S')
    entries = batch['entries']
    repairs = [(Path(row['old']), Path(row['new'])) for row in batch.get('folder_repairs', [])]
    blocked = [(a, b) for a, b in repairs if (os.path.lexists(a) and not (a.is_dir() and not any(a.iterdir())))
               or not b.is_dir() or b.is_symlink() or b.is_junction()]
    if blocked:
        counts['skipped'] += len(blocked)
        emit('WARNING', '目录原名已占用或现目录不可用，本批未撤销')
        return _finish_action('撤销', counts, started, emit)
    def undo_target(path):
        for old, new in repairs:
            if path.is_relative_to(old):
                return remap_archive_path(path, old, new)
        return path

    subtitles = {os.path.normcase(str(Path(e['new']).absolute())): e for e in entries
                 if Path(e['new']).suffix.lower() in SUB_EXTS}
    videos = [entry for entry in reversed(entries)
              if not entry.get('undone') and Path(entry['new']).suffix.lower() not in SUB_EXTS]
    for index, entry in enumerate(videos, 1):
        recorded, target = Path(entry['new']).absolute(), Path(entry['old']).absolute()
        if progress:
            progress(index, len(videos), recorded.name)
        try:
            current, reason = _find_undo_video(recorded, folder)
        except OSError as exc:
            counts['failed'] += 1
            emit('ERROR', f'搜索失败：{recorded}；{exc}')
            continue
        if current is None:
            counts['skipped'] += 1
            emit('WARNING', reason)
            continue
        target = undo_target(target)
        if current != target:
            if not _change_path(current, target, '视频', '撤销', emit, counts):
                continue
            changed.append((current, target, '视频'))
        entry['undone'] = stamp
        counts['outcomes'].append({'old': entry['old'], 'new': entry['new'],
                                  'state': '已撤销', 'detail': '视频已恢复原名'})
        prefix = current.stem + '.'
        try:
            for sub in current.parent.iterdir():
                if (not sub.name.startswith(prefix) or sub.suffix.lower() not in SUB_EXTS
                        or not sub.is_file() or sub.is_symlink()):
                    continue
                recorded_sub = recorded.with_name(sub.name)
                sub_entry = subtitles.get(os.path.normcase(str(recorded_sub)))
                if sub_entry is not None and sub_entry.get('undone'):
                    continue
                sub_target = (Path(sub_entry['old']).absolute() if sub_entry is not None
                              else target.with_name(target.stem + sub.name[len(current.stem):]))
                sub_target = undo_target(sub_target)
                if sub == sub_target and sub_entry is not None:
                    sub_entry['undone'] = stamp
                    continue
                if _change_path(sub, sub_target, '字幕', '撤销', emit, counts):
                    changed.append((sub, sub_target, '字幕'))
                    if sub_entry is not None:
                        sub_entry['undone'] = stamp
        except OSError as exc:
            counts['failed'] += 1
            emit('ERROR', f'扫描联动字幕失败：{current.parent}；{exc}')
    restored_folders = []
    for old, new in reversed(repairs):
        if old.is_dir() and not any(old.iterdir()):
            try:
                old.rmdir()
            except OSError:
                pass
        if _change_path(new, old, '目录', '撤销补全', emit, counts):
            changed.append((new, old, '目录'))
            restored_folders.append((new, old))
    if changed:
        batch['undo_closed'] = stamp
        _persist_changes(log_path, batches, changed, emit)
        cleanup_archive_directories(batch.get('created_dirs', []), emit, restored_folders)
        emit('INFO', '本批已退出撤销队列；详细操作仍保留在历史文件及日志。')
    return _finish_action("撤销", counts, started, emit)

def main():
    ap = argparse.ArgumentParser(description="video renamer reference")
    ap.add_argument("root", nargs="?")
    ap.add_argument("--rules", help="可选：自定义识别规则")
    ap.add_argument("--options", help="可选：GuessIt YAML 配置")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", metavar="LOG")
    ap.add_argument("--log", default="rename_log.json")
    args = ap.parse_args()

    if args.undo:
        undo(args.undo, folder=args.root)
        return

    if not args.root:
        ap.error("root is required unless using --undo")

    token = os.environ.get("TMDB_API_KEY") or os.environ.get("TMDB_API") or os.environ.get("TMDB_TOKEN")
    plan = plan_renames(args.root, args.rules, args.options, token=token)
    if args.apply:
        apply_plan(plan, args.log)
    else:
        preview(plan)


if __name__ == "__main__":
    main()
