"""renamer.py 整合参考版：probe → 规则+guessit → 套模板 → 预览/执行/撤销 → TMDB 补中文名"""
import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections import defaultdict
from fractions import Fraction
from pathlib import Path

import requests
import yaml
from guessit import guessit

FOLDER_TPL = "{title} ({year}) {{tmdb-{tmdbid}}}"
FILE_TPL = "{title}.{year}.{season_episode}.{videoFormat}.{resourceType}.{effect}.{videoCodec}.{bit_depth}.{fps}.{audioCodec}-{releaseGroup}{fileExt}"
VIDEO_EXTS = {".mkv", ".mp4", ".avi", ".ts", ".m2ts", ".mov", ".wmv", ".webm", ".flv"}
SUB_EXTS = {".srt", ".ass", ".ssa", ".sub"}
BASE = "https://api.themoviedb.org/3"
CACHE_PATH = Path.home() / "Documents" / "Renamer" / "tmdb_cache.json"
CACHE_ENABLED = False
CACHE_HOURS = 72


def _run_ffprobe(path):
    exe = shutil.which("ffprobe")
    if not exe:
        raise RuntimeError("ffprobe not in PATH")
    p = subprocess.run([exe, "-v", "error", "-show_streams", "-show_format", "-of", "json", path],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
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


def probe(path):
    data = _run_ffprobe(path)
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    audio = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
    fmt = data.get("format", {})
    if video is None:
        raise RuntimeError("no video stream")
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
    a_codec = (audio.get("codec_name") or "").lower() if audio else ""
    channels = (audio or {}).get("channels")
    return {
        "resolution": "2160p" if width >= 3000 else "1080p" if width >= 1400 else "720p" if width >= 900 else "480p" if width >= 640 else f"{width}p",
        "width": width,
        "height": int(video.get("height", 0) or 0),
        "hdr": hdr,
        "video_codec_raw": (video.get("codec_name") or "").lower(),
        "frame_rate": round(_frac_to_float(video.get("avg_frame_rate")), 3) if video.get("avg_frame_rate") else None,
        "audio_codec_raw": a_codec,
        "audio_profile": (audio or {}).get("profile") or "",
        "audio_channels": {8: "7.1", 7: "6.1", 6: "5.1", 5: "5.0", 4: "4.0", 3: "2.1", 2: "2.0", 1: "1.0"}.get(channels, ""),
        "pix_fmt": video.get("pix_fmt"),
        "bits_per_raw_sample": video.get("bits_per_raw_sample"),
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


def load_rules(path):
    rules = []
    with io.open(path, encoding="utf-8") as f:
        for ln in f:
            s = ln.strip()
            if not s or s.startswith("#"):
                continue
            if " => " in s:
                left, right = s.split(" => ", 1)
                rules.append((left, right))
    return rules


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
        ptype = g.get("type") or ("tv" if episode is not None else "movie")
    return {
        "title": g.get("title") or "",
        "type": ptype,
        "season": season,
        "episode": episode,
        "year": g.get("year"),
        "source": g.get("source") or "",
        "release_group": g.get("release_group") or "",
        "lock": lock,
        "original_name": original_name,
    }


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
    return {"web": "WEB-DL", "web-dl": "WEB-DL", "bluray": "BluRay", "blu-ray": "BluRay",
            "remux": "Remux", "hdtv": "HDTV"}.get(str(source).lower(), str(source).upper())


LOSSLESS_AUDIO_KEYS = ("dts-hd ma", "dts-hd hra", "truehd", "flac", "pcm")


def infer_blu_ray(probed, parsed=None):
    audio = (probed.get("audio_codec_raw") or "").lower()
    profile = (probed.get("audio_profile") or "").lower()
    bitrate = probed.get("video_bitrate") or probed.get("total_bitrate") or 0
    is_lossless = any(k in audio or k in profile for k in LOSSLESS_AUDIO_KEYS)
    if not is_lossless:
        return ""
    res = probed.get("resolution")
    threshold = {"2160p": 40_000_000, "1080p": 20_000_000}.get(res, 12_000_000)
    return "REMUX" if bitrate >= threshold else "BluRay"


def fmt_fps(fps):
    return f"{fps:g}fps" if fps else ""


def fmt_bit_depth(pix_fmt, bits):
    if bits:
        return f"{int(bits)}-bit"
    if not pix_fmt:
        return "8-bit"
    for b in ("12", "10"):
        if b in pix_fmt:
            return f"{int(b)}-bit"
    return "8-bit"


def fmt_audio_codec(raw, profile, channels):
    if not raw:
        return ""
    tag = {"aac": "AAC", "ac3": "AC3", "eac3": "EAC3", "dts": "DTS",
           "truehd": "TrueHD", "flac": "FLAC", "opus": "Opus", "mp3": "MP3"}.get(raw, raw.upper())
    if raw == "dts":
        p = (profile or "").upper()
        if "MA" in p:
            tag = "DTS-HD MA"
        elif "HRA" in p or "HIGH RESOLUTION" in p:
            tag = "DTS-HD HRA"
    return f"{tag} {channels}" if channels else tag


def build_fields(parsed, probed, title_cn, tmdbid=None, file_ext=".mkv", original_name=""):
    return {
        "title": title_cn,
        "year": parsed.get("year") or "",
        "season_episode": fmt_season_episode(parsed.get("season"), parsed.get("episode")),
        "videoFormat": probed.get("resolution", ""),
        "resourceType": fmt_resource_type(parsed.get("source")),
        "effect": fmt_effect(probed.get("hdr")),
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


def resolve_title_cn(token, parsed):
    lock = parsed.get("lock")
    if lock and lock.get("tmdbid"):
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


def probe_mediainfo(path, mediainfo_path=None):
    try:
        from pymediainfo import MediaInfo
    except Exception:
        raise RuntimeError("pymediainfo 未安装")
    if mediainfo_path:
        mi = MediaInfo.parse(path, library_file=mediainfo_path)
    else:
        mi = MediaInfo.parse(path)
    video = next((t for t in mi.tracks if t.track_type == "Video"), None)
    audio = next((t for t in mi.tracks if t.track_type == "Audio"), None)
    general = next((t for t in mi.tracks if t.track_type == "General"), None)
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
    a_codec = (getattr(audio, "format", "") or "") if audio else ""
    channels = int(getattr(audio, "channel_s", 0) or 0) if audio else 0
    bits = getattr(video, "bits_per_raw_sample", None) or getattr(video, "bits_per_pixel", None)
    return {
        "resolution": "2160p" if width >= 3000 else "1080p" if width >= 1400 else "720p" if width >= 900 else "480p" if width >= 640 else f"{width}p",
        "width": width,
        "height": int(video.height or 0),
        "hdr": hdr,
        "video_codec_raw": (video.format or "").lower(),
        "frame_rate": float(video.frame_rate) if getattr(video, "frame_rate", None) else None,
        "audio_codec_raw": a_codec.lower(),
        "audio_profile": getattr(audio, "format_profile", "") if audio else "",
        "audio_channels": {8: "7.1", 7: "6.1", 6: "5.1", 5: "5.0", 4: "4.0", 3: "2.1", 2: "2.0", 1: "1.0"}.get(channels, ""),
        "pix_fmt": getattr(video, "color_space", "") or "",
        "bits_per_raw_sample": bits,
        "video_bitrate": int(video.bit_rate or 0) or None,
        "total_bitrate": int(general.overall_bit_rate or 0) if general else None,
    }


def probe_any(path, engine="ffprobe", mediainfo_path=None):
    if engine == "mediainfo":
        try:
            return probe_mediainfo(path, mediainfo_path)
        except Exception:
            pass
    return probe(path)


def iter_videos(root):
    for dirpath, _, files in os.walk(root):
        for f in files:
            p = Path(dirpath) / f
            if p.suffix.lower() in VIDEO_EXTS:
                yield p


def find_subtitles(video: Path):
    return [p for p in video.parent.iterdir()
            if p.suffix.lower() in SUB_EXTS and p.name.startswith(video.stem + ".")]


def plan_renames(root, rules_path, options_path, token=None, title_overrides=None,
                 engine="ffprobe", mediainfo_path=None):
    rules = load_rules(rules_path)
    with open(options_path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    plan = []
    for video in sorted(iter_videos(root)):
        try:
            parsed = parse_one(video.name, rules, cfg)
            probed = probe_any(str(video), engine, mediainfo_path)
            title_cn, tmdbid, status = "", None, "no_token"
            if token:
                res = resolve_title_cn(token, parsed)
                if res.get("status") == "matched":
                    title_cn = res["pick"]["title_cn"]
                    tmdbid = res["pick"]["tmdbid"]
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
            fields = build_fields(parsed, probed, title_cn, tmdbid, video.suffix.lower(), video.name)
            new_name = render(FILE_TPL, fields)
            new_video = video.with_name(new_name)
            subs = []
            for s in find_subtitles(video):
                suffix = s.name[len(video.stem):]
                subs.append({"old": str(s), "new": str(new_video.with_name(Path(new_name).stem + suffix))})
            plan.append({"old": str(video), "new": str(new_video), "subs": subs,
                         "status": status, "title_cn": title_cn, "tmdbid": tmdbid,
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


def apply_plan(plan, log_path="rename_log.json"):
    entries = []
    for item in plan:
        if "error" in item:
            continue
        if Path(item["new"]).exists():
            print("EXISTS, skip:", item["new"])
            continue
        os.replace(item["old"], item["new"])
        entries.append({"old": item["old"], "new": item["new"]})
        for s in item["subs"]:
            if Path(s["new"]).exists():
                print("EXISTS, skip sub:", s["new"])
                continue
            os.replace(s["old"], s["new"])
            entries.append({"old": s["old"], "new": s["new"]})
    with open(log_path, "w", encoding="utf-8") as f:
        json.dump({"created": time.strftime("%Y-%m-%d %H:%M:%S"), "entries": entries},
                  f, ensure_ascii=False, indent=2)
    print(f"renamed {len(entries)} items, log -> {log_path}")


def undo(log_path):
    with open(log_path, encoding="utf-8") as f:
        log = json.load(f)
    for entry in reversed(log["entries"]):
        if Path(entry["new"]).exists() and not Path(entry["old"]).exists():
            os.replace(entry["new"], entry["old"])
    print("undo done")


def main():
    ap = argparse.ArgumentParser(description="video renamer reference")
    ap.add_argument("root")
    ap.add_argument("--rules", default="custom_words.txt")
    ap.add_argument("--options", default="options.yaml")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", metavar="LOG")
    ap.add_argument("--log", default="rename_log.json")
    args = ap.parse_args()

    if args.undo:
        undo(args.undo)
        return

    token = os.environ.get("TMDB_API_KEY") or os.environ.get("TMDB_API") or os.environ.get("TMDB_TOKEN")
    plan = plan_renames(args.root, args.rules, args.options, token=token)
    if args.apply:
        apply_plan(plan, args.log)
    else:
        preview(plan)


if __name__ == "__main__":
    main()
