#!/opt/bazarr/venv/bin/python
"""
Autonomous Arabic Subtitle Downloader & Auto-Muxer (sub_automux)
---------------------------------------------------------------
Monitors /sdcard/Media/{Movies,Series,Videos} 24/7.
For any video with fewer than TARGET_SUBS (3) embedded Arabic subtitle tracks:
1. Finds up to 3 distinct Arabic subtitles (external files, SubSource API, and
   Bazarr's subliminal_patch providers as fallback).
2. Normalizes subtitle encoding to UTF-8 (handles cp1256 / iso-8859-6 / utf-16).
3. Losslessly embeds (muxes) them into the video container via `ffmpeg -c copy`
   so iPad / mobile / TV players see them inside the file automatically.
"""

import fcntl
import hashlib
import io
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# Reuse Bazarr's bundled dependencies (requests, guessit, subliminal_patch, etc.)
sys.path.insert(0, "/opt/bazarr/libs")
sys.path.insert(0, "/opt/bazarr/custom_libs")

import requests
from guessit import guessit

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
WATCH_DIRS = [
    "/sdcard/Media/Movies",
    "/sdcard/Media/Series",
    "/sdcard/Media/Videos",
]
VIDEO_EXTS = {".mkv", ".mp4", ".m4v"}
IGNORE_PATTERNS = (".part", ".tmp", ".!qb", ".downloading", ".submux_")

TARGET_ARABIC_SUBS = 3
SCAN_INTERVAL_SEC = 60
STABILITY_WAIT_SEC = 10
MIN_DISK_MARGIN_BYTES = 256 * 1024 * 1024
RETRY_COOLDOWN_SEC = 12 * 3600  # Retry incomplete files every 12h
ERROR_RETRY_SEC = 300           # Retry transient mux errors after 5m
ZIP_CACHE_TTL_SEC = 2 * 3600    # Cache season-pack ZIPs for 2h
API_CACHE_TTL_SEC = 1800        # Cache SubSource search/list results for 30m

STATE_DIR = Path("/var/lib/sub_automux")
CACHE_DIR = Path("/tmp/sub_automux_cache")
LOG_FILE = STATE_DIR / "sub_automux.log"
DB_FILE = STATE_DIR / "state.db"
CONFIG_FILE = STATE_DIR / "config.json"
LOCK_FILE = STATE_DIR / "sub_automux.lock"

DEFAULT_CONFIG = {
    "subsource_api_key": os.environ.get("SUBSOURCE_API_KEY", ""),
    "target_arabic_subs": TARGET_ARABIC_SUBS,
    "jellyfin_url": os.environ.get("JELLYFIN_URL", "http://127.0.0.1:8096"),
    "jellyfin_api_key": os.environ.get("JELLYFIN_API_KEY", ""),
}

ARABIC_LANG_CODES = {"ara", "ar", "arabic"}

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
STATE_DIR.mkdir(parents=True, exist_ok=True)
CACHE_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        RotatingFileHandler(LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger("sub_automux")


def load_config() -> dict:
    if not CONFIG_FILE.exists():
        CONFIG_FILE.write_text(json.dumps(DEFAULT_CONFIG, indent=2), encoding="utf-8")
        return dict(DEFAULT_CONFIG)
    try:
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        for k, v in DEFAULT_CONFIG.items():
            cfg.setdefault(k, v)
        return cfg
    except Exception as exc:
        log.warning("Failed to read config.json, using defaults: %s", exc)
        return dict(DEFAULT_CONFIG)


# ---------------------------------------------------------------------------
# SQLite State Tracking
# ---------------------------------------------------------------------------
def init_db() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_FILE))
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS processed_files (
            path TEXT PRIMARY KEY,
            size INTEGER NOT NULL,
            mtime REAL NOT NULL,
            arabic_count INTEGER NOT NULL,
            last_attempt REAL NOT NULL,
            status TEXT NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def should_skip_file(conn: sqlite3.Connection, path: str, size: int, mtime: float, target: int) -> bool:
    row = conn.execute(
        "SELECT size, mtime, arabic_count, last_attempt, status FROM processed_files WHERE path = ?",
        (path,),
    ).fetchone()
    if not row:
        return False
    prev_size, prev_mtime, prev_count, last_attempt, status = row
    if prev_size != size or abs(prev_mtime - mtime) > 1.0:
        return False
    if prev_count >= target or status == "complete":
        return True
    cooldown = ERROR_RETRY_SEC if status == "error" else RETRY_COOLDOWN_SEC
    if time.time() - last_attempt < cooldown:
        return True
    return False


def record_file_state(
    conn: sqlite3.Connection, path: str, size: int, mtime: float, arabic_count: int, status: str
) -> None:
    conn.execute(
        """
        INSERT INTO processed_files (path, size, mtime, arabic_count, last_attempt, status)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(path) DO UPDATE SET
            size = excluded.size,
            mtime = excluded.mtime,
            arabic_count = excluded.arabic_count,
            last_attempt = excluded.last_attempt,
            status = excluded.status
        """,
        (path, size, mtime, arabic_count, time.time(), status),
    )
    conn.commit()


# ---------------------------------------------------------------------------
# FFprobe / Stream Inspection
# ---------------------------------------------------------------------------
def probe_streams(video_path: str) -> Optional[dict]:
    try:
        res = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=index,codec_type,codec_name:stream_tags=language,title",
                "-of",
                "json",
                video_path,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if res.returncode != 0:
            log.warning("ffprobe failed for %s: %s", video_path, res.stderr.strip())
            return None
        return json.loads(res.stdout)
    except Exception as exc:
        log.warning("ffprobe error for %s: %s", video_path, exc)
        return None


def count_embedded_subtitles(probe_data: dict) -> Tuple[int, int]:
    """Returns (total_subtitle_streams, arabic_subtitle_streams)."""
    streams = probe_data.get("streams", [])
    sub_streams = [s for s in streams if s.get("codec_type") == "subtitle"]
    arabic_count = 0
    for s in sub_streams:
        tags = {k.lower(): str(v).lower() for k, v in (s.get("tags") or {}).items()}
        lang = tags.get("language", "").strip()
        title = tags.get("title", "").strip()
        if lang in ARABIC_LANG_CODES or "arabic" in title or "عرب" in title:
            arabic_count += 1
    return len(sub_streams), arabic_count


# ---------------------------------------------------------------------------
# Encoding Normalization & Deduplication
# ---------------------------------------------------------------------------
def decode_subtitle_bytes(raw: bytes) -> Optional[str]:
    if not raw or len(raw.strip()) < 40:
        return None
    encodings = ["utf-8-sig", "utf-8"]
    # Only try utf-16 when BOM or null bytes are present so cp1256 isn't misread as CJK
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in raw[:120]:
        encodings.append("utf-16")
    encodings.extend(["cp1256", "iso-8859-6"])

    for enc in encodings:
        try:
            text = raw.decode(enc)
        except UnicodeDecodeError:
            continue
        has_cues = text.count("-->") >= 5 or text.count("Dialogue:") >= 5
        ar_chars = len(re.findall(r"[\u0600-\u06FF]", text))
        if has_cues and ar_chars >= 20:
            return text
    return None


def normalize_srt_content(raw: bytes) -> Optional[bytes]:
    text = decode_subtitle_bytes(raw)
    if not text:
        return None
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip() + "\n"
    return text.encode("utf-8")


def content_hash(utf8_bytes: bytes) -> str:
    return hashlib.md5(utf8_bytes).hexdigest()


def dialogue_fingerprint(utf8_bytes: bytes) -> str:
    """Fingerprint core Arabic dialogue lines to prefer genuinely distinct translations."""
    text = utf8_bytes.decode("utf-8", errors="ignore")
    ar_lines = [
        re.sub(r"[^\u0600-\u06FF0-9]", "", line)
        for line in text.splitlines()
        if re.search(r"[\u0600-\u06FF]", line)
    ]
    core = "|".join(l for l in ar_lines[:40] if l)
    return hashlib.md5(core.encode("utf-8")).hexdigest()


def is_valid_sub_for_ffmpeg(utf8_bytes: bytes, sub_ext: str) -> bool:
    safe_ext = sub_ext if sub_ext in (".srt", ".ass", ".ssa", ".vtt") else ".srt"
    try:
        with tempfile.NamedTemporaryFile(suffix=safe_ext, prefix="subchk_") as tf:
            tf.write(utf8_bytes)
            tf.flush()
            res = subprocess.run(
                ["ffmpeg", "-v", "error", "-i", tf.name, "-c", "copy", "-f", "matroska", "-y", "/dev/null"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            return res.returncode == 0
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Subtitle Extraction from Archives
# ---------------------------------------------------------------------------
def detect_sub_ext(utf8_bytes: bytes, fallback_name: str = "") -> str:
    ext = os.path.splitext(fallback_name)[1].lower()
    if ext in (".srt", ".ass", ".ssa", ".vtt"):
        return ext
    head = utf8_bytes[:300].decode("utf-8", errors="ignore")
    if "[Script Info]" in head or "Dialogue:" in head:
        return ".ass"
    if head.lstrip().startswith("WEBVTT"):
        return ".vtt"
    return ".srt"


def pick_episode_entry(
    sub_entries: List[str], is_episode: bool, season: Optional[int], episode: Optional[int]
) -> Optional[str]:
    if not sub_entries:
        return None
    if is_episode and season is not None and episode is not None:
        tier_patterns = [
            rf"[Ss]0*{season}[Ee]0*{episode}(?!\d)",
            rf"(?<!\d){season}[xX]0*{episode}(?!\d)",
            rf"[Ee]pisode[\s._-]*0*{episode}(?!\d)",
            rf"(?<!\d){season}{episode:02d}(?!\d)",
            rf"(?<![A-Za-z0-9])[Ee]0*{episode}(?!\d)",
        ]
        if len(sub_entries) > 1:
            tier_patterns.append(rf"^(?:0*{episode}|\D*?(?:ep|e|\s)0*{episode})(?:\D|$)")
        for pat in tier_patterns:
            srt_hits = [
                n for n in sub_entries
                if n.lower().endswith(".srt") and re.search(pat, os.path.basename(n))
            ]
            if srt_hits:
                return srt_hits[0]
            other_hits = [n for n in sub_entries if re.search(pat, os.path.basename(n))]
            if other_hits:
                return other_hits[0]
        if len(sub_entries) == 1:
            return sub_entries[0]
        return None
    srts = [n for n in sub_entries if n.lower().endswith(".srt")]
    return srts[0] if srts else sub_entries[0]


def extract_sub_from_archive(
    archive_bytes: bytes, is_episode: bool, season: Optional[int], episode: Optional[int]
) -> Optional[Tuple[str, str, bytes]]:
    # 1. ZIP archive
    if archive_bytes[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
                sub_entries = [
                    n for n in zf.namelist()
                    if not n.endswith("/") and n.lower().endswith((".srt", ".ass", ".ssa", ".vtt"))
                ]
                chosen = pick_episode_entry(sub_entries, is_episode, season, episode)
                if not chosen:
                    return None
                norm = normalize_srt_content(zf.read(chosen))
                if not norm:
                    return None
                fname = os.path.basename(chosen)
                return (fname, detect_sub_ext(norm, fname), norm)
        except Exception as exc:
            log.debug("Zip extraction failed: %s", exc)
            return None

    # 2. 7z archive (using py7zr bundled in Bazarr)
    if archive_bytes[:6] == b"7z\xbc\xaf'\x1c":
        try:
            import py7zr
            with py7zr.SevenZipFile(io.BytesIO(archive_bytes), mode="r") as sz:
                all_names = sz.getnames()
                sub_entries = [
                    n for n in all_names
                    if n.lower().endswith((".srt", ".ass", ".ssa", ".vtt"))
                ]
                chosen = pick_episode_entry(sub_entries, is_episode, season, episode)
                if not chosen:
                    return None
                extracted = sz.read([chosen])
                raw = extracted[chosen].read()
                norm = normalize_srt_content(raw)
                if not norm:
                    return None
                fname = os.path.basename(chosen)
                return (fname, detect_sub_ext(norm, fname), norm)
        except Exception as exc:
            log.debug("7z extraction failed: %s", exc)
            return None

    # 3. Raw subtitle text directly
    norm = normalize_srt_content(archive_bytes)
    if norm:
        ext = detect_sub_ext(norm)
        return (f"subtitle{ext}", ext, norm)
    return None


# ---------------------------------------------------------------------------
# SubSource API Client
# ---------------------------------------------------------------------------
class SubSourceClient:
    BASE_URL = "https://api.subsource.net/api/v1"

    def __init__(self, api_key: str):
        self.api_key = api_key
        self.session = requests.Session()
        self.session.headers.update({
            "X-API-Key": api_key,
            "User-Agent": "SubAutoMux/1.0",
        })
        self._search_cache: Dict[Tuple, Tuple[float, Optional[int]]] = {}
        self._list_cache: Dict[int, Tuple[float, List[dict]]] = {}

    def close(self) -> None:
        try:
            self.session.close()
        except Exception:
            pass

    def _get_with_retry(self, url: str, params: Optional[dict] = None, timeout: int = 20) -> Optional[requests.Response]:
        for attempt in range(2):
            try:
                r = self.session.get(url, params=params, timeout=timeout)
                if r.status_code == 429:
                    wait = min(30, int(r.headers.get("Retry-After", "5") or 5))
                    log.warning("SubSource rate limited (429); sleeping %ds", wait)
                    time.sleep(wait)
                    continue
                return r
            except Exception as exc:
                if attempt == 0:
                    time.sleep(2)
                else:
                    log.warning("SubSource request error %s: %s", url, exc)
        return None

    def search_movie_id(
        self, title: str, is_episode: bool, year: Optional[int], season: Optional[int]
    ) -> Optional[int]:
        if not title:
            return None

        cache_key = (title.lower().strip(), is_episode, year, season)
        now = time.time()
        cached = self._search_cache.get(cache_key)
        if cached and now - cached[0] < API_CACHE_TTL_SEC:
            return cached[1]

        params = {"searchType": "text", "q": title}
        if is_episode and season is not None:
            params["season"] = season

        r = self._get_with_retry(f"{self.BASE_URL}/movies/search", params=params, timeout=20)
        data = []
        if r is not None and r.status_code == 200:
            data = r.json().get("data") or []
        elif r is not None:
            log.warning("SubSource search HTTP %s for %s", r.status_code, title)

        # Retry without season filter if season search returned empty
        if not data and is_episode and season is not None:
            r2 = self._get_with_retry(
                f"{self.BASE_URL}/movies/search",
                params={"searchType": "text", "q": title},
                timeout=20,
            )
            if r2 is not None and r2.status_code == 200:
                data = r2.json().get("data") or []

        if not data:
            self._search_cache[cache_key] = (now, None)
            return None

        target_type = "tvseries" if is_episode else "movie"
        title_lower = title.lower().strip()

        def score_item(item: dict) -> int:
            s = 0
            item_title = str(item.get("title") or "").lower().strip()
            alt_title = str(item.get("alternateTitle") or "").lower().strip()
            if item_title == title_lower or alt_title == title_lower:
                s += 50
            elif title_lower in item_title or title_lower in alt_title:
                s += 25
            if item.get("type") == target_type:
                s += 20
            if is_episode and season is not None and item.get("season") == season:
                s += 40
            if year and item.get("releaseYear") == year:
                s += 15
            if item.get("subtitleCount", 0) > 0:
                s += 5
            return s

        best = max(data, key=score_item)
        mid = best.get("movieId") if score_item(best) >= 25 else None
        self._search_cache[cache_key] = (now, mid)
        return mid

    def list_arabic_subtitles(self, movie_id: int) -> List[dict]:
        now = time.time()
        cached = self._list_cache.get(movie_id)
        if cached and now - cached[0] < API_CACHE_TTL_SEC:
            return cached[1]

        r = self._get_with_retry(
            f"{self.BASE_URL}/subtitles",
            params={"movieId": movie_id, "language": "arabic", "limit": 100},
            timeout=20,
        )
        if r is None or r.status_code != 200:
            return []
        items = r.json().get("data") or []
        self._list_cache[movie_id] = (now, items)
        return items

    def download_subtitle(self, subtitle_id: int) -> Optional[bytes]:
        cache_path = CACHE_DIR / f"subsource_{subtitle_id}.bin"
        if cache_path.exists():
            age = time.time() - cache_path.stat().st_mtime
            if age < ZIP_CACHE_TTL_SEC:
                return cache_path.read_bytes()

        r = self._get_with_retry(f"{self.BASE_URL}/subtitles/{subtitle_id}/download", timeout=30)
        if r is not None and r.status_code == 200 and r.content:
            cache_path.write_bytes(r.content)
            return r.content
        if r is not None:
            log.warning("SubSource download %s returned HTTP %s", subtitle_id, r.status_code)
        return None


def score_sub_candidate(
    sub_item: dict,
    video_info: dict,
    is_episode: bool,
    season: Optional[int],
    episode: Optional[int],
) -> int:
    releases = sub_item.get("releaseInfo") or []
    rel_text = " ".join(str(x) for x in releases).lower()
    score = 0

    if is_episode and season is not None and episode is not None:
        is_range_pack = bool(re.search(r"s0*\d+\s*[-~]\s*s?0*\d+|s0*\d+e0*\d+\s*[-~]\s*e?0*\d+", rel_text))
        ep_matches = re.findall(r"s0*(\d+)e0*(\d+)", rel_text)
        if ep_matches and not is_range_pack:
            if any(int(s) == season and int(e) == episode for s, e in ep_matches):
                score += 100  # Exact episode match!
            else:
                return -1000  # Different episode
        elif is_range_pack or re.search(rf"s0*{season}(?!e\d)", rel_text) or f"season {season}" in rel_text:
            score += 50  # Season / multi-season pack

    for key in ("source", "screen_size", "release_group", "video_codec"):
        val = video_info.get(key)
        if val and str(val).lower() in rel_text:
            score += 15

    # Prefer human-made over machine/auto if indicated
    if "machine" in rel_text or "google translate" in rel_text:
        score -= 20

    return score


# ---------------------------------------------------------------------------
# Fallback: Subliminal Patch (Movies/Series)
# ---------------------------------------------------------------------------
def fetch_fallback_subliminal(
    video_path: str, existing_hashes: set, needed: int
) -> List[Tuple[str, str, bytes]]:
    if needed <= 0:
        return []
    results: List[Tuple[str, str, bytes]] = []
    try:
        from subliminal.cache import region
        try:
            region.configure("dogpile.cache.memory")
        except Exception:
            pass
        from subzero.language import Language
        from subliminal.video import Video
        from subliminal_patch.core import SZAsyncProviderPool

        video = Video.fromname(os.path.basename(video_path))
        providers = ["yifysubtitles", "subf2m", "bsplayer"]
        provider_configs = {
            "subf2m": {
                "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "verify_ssl": True,
            }
        }
        pool = SZAsyncProviderPool(providers=providers, provider_configs=provider_configs)
        try:
            subs = pool.list_subtitles(video, {Language("ara")})
            for sub in subs:
                if len(results) >= needed:
                    break
                try:
                    pool.download_subtitles([sub])
                    if not sub.content:
                        continue
                    norm = normalize_srt_content(sub.content)
                    if not norm:
                        continue
                    sub_ext = detect_sub_ext(norm)
                    if not is_valid_sub_for_ffmpeg(norm, sub_ext):
                        continue
                    h = content_hash(norm)
                    if h in existing_hashes:
                        continue
                    existing_hashes.add(h)
                    results.append((f"{sub.provider_name}", sub_ext, norm))
                except Exception:
                    continue
        finally:
            try:
                pool.terminate()
            except Exception:
                pass
    except Exception as exc:
        log.debug("Fallback subliminal error: %s", exc)
    return results


# ---------------------------------------------------------------------------
# External Sidecar Subtitles Check
# ---------------------------------------------------------------------------
def collect_local_arabic_subs(video_path: str, existing_hashes: set, needed: int) -> List[Tuple[str, str, bytes]]:
    if needed <= 0:
        return []
    results: List[Tuple[str, str, bytes]] = []
    vp = Path(video_path)
    stem = vp.stem
    for sibling in sorted(vp.parent.iterdir()):
        if not sibling.is_file():
            continue
        if sibling.suffix.lower() not in (".srt", ".ass", ".ssa", ".vtt"):
            continue
        name_lower = sibling.name.lower()
        if not sibling.name.startswith(stem):
            continue
        is_ar_tag = any(tag in name_lower for tag in (".ar.", ".ara.", ".arabic.", ".ar_", "_ar."))
        is_exact_stem = sibling.stem == stem
        if is_ar_tag or is_exact_stem:
            norm = normalize_srt_content(sibling.read_bytes())
            if norm:
                sub_ext = detect_sub_ext(norm, sibling.name)
                if not is_valid_sub_for_ffmpeg(norm, sub_ext):
                    continue
                h = content_hash(norm)
                if h not in existing_hashes:
                    existing_hashes.add(h)
                    results.append(("Local", sub_ext, norm))
                    if len(results) >= needed:
                        break
    return results


# ---------------------------------------------------------------------------
# Lossless Muxing with FFmpeg
# ---------------------------------------------------------------------------
def mux_subtitles(
    video_path: str,
    subs: List[Tuple[str, str, bytes]],
    existing_sub_count: int,
    existing_arabic_count: int,
) -> bool:
    if not subs:
        return False

    vp = Path(video_path)
    ext = vp.suffix.lower()
    orig_size = vp.stat().st_size
    free_bytes = shutil.disk_usage(vp.parent).free
    if free_bytes < orig_size + MIN_DISK_MARGIN_BYTES:
        log.error(
            "Insufficient free disk space (%d MB free, need %d MB) for %s",
            free_bytes // (1024 * 1024),
            (orig_size + MIN_DISK_MARGIN_BYTES) // (1024 * 1024),
            vp.name,
        )
        return False
    temp_out = vp.parent / f".submux_{vp.name}"

    with tempfile.TemporaryDirectory(prefix="submux_") as tmpdir:
        sub_files: List[Tuple[str, str]] = []
        for idx, (label, sub_ext, data) in enumerate(subs, start=1):
            safe_ext = sub_ext if sub_ext in (".srt", ".ass", ".ssa", ".vtt") else ".srt"
            sub_path = os.path.join(tmpdir, f"ar_{idx}{safe_ext}")
            with open(sub_path, "wb") as f:
                f.write(data)
            sub_files.append((label, sub_path))

        cmd = ["ffmpeg", "-y", "-v", "error", "-i", video_path]
        for _, sp in sub_files:
            cmd.extend(["-i", sp])

        cmd.extend(["-map", "0"])
        for i in range(len(sub_files)):
            cmd.extend(["-map", f"{i + 1}:0"])

        cmd.extend(["-c", "copy"])
        if ext in (".mp4", ".m4v"):
            # MP4 requires mov_text for subtitle streams
            for i in range(len(sub_files)):
                s_idx = existing_sub_count + i
                cmd.extend([f"-c:s:{s_idx}", "mov_text"])

        for i, (label, _) in enumerate(sub_files):
            s_idx = existing_sub_count + i
            ar_num = existing_arabic_count + i + 1
            clean_label = re.sub(r"[^\w\s.\-]", "", label)[:32].strip()
            title = f"Arabic {ar_num} ({clean_label})" if clean_label else f"Arabic {ar_num}"
            cmd.extend([
                f"-metadata:s:s:{s_idx}", "language=ara",
                f"-metadata:s:s:{s_idx}", f"title={title}",
            ])
            if ext in (".mp4", ".m4v"):
                cmd.extend([f"-metadata:s:s:{s_idx}", f"handler_name={title}"])

        if existing_arabic_count == 0:
            cmd.extend([f"-disposition:s:{existing_sub_count}", "default"])

        cmd.append(str(temp_out))

        log.info("Muxing %d Arabic subtitle(s) into: %s", len(sub_files), vp.name)
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=1800)
        if res.returncode != 0 or not temp_out.exists():
            log.error("ffmpeg mux failed for %s: %s", vp.name, res.stderr.strip())
            if temp_out.exists():
                temp_out.unlink(missing_ok=True)
            return False

        # Verify output integrity
        orig_size = vp.stat().st_size
        new_size = temp_out.stat().st_size
        if new_size < orig_size * 0.9:
            log.error("Muxed output suspiciously small (%d vs %d), aborting replace!", new_size, orig_size)
            temp_out.unlink(missing_ok=True)
            return False

        probe_new = probe_streams(str(temp_out))
        if not probe_new:
            log.error("ffprobe verification failed on muxed output, aborting replace!")
            temp_out.unlink(missing_ok=True)
            return False

        _, new_ar_count = count_embedded_subtitles(probe_new)
        if new_ar_count <= existing_arabic_count:
            log.error("New Arabic count (%d) did not increase, aborting replace!", new_ar_count)
            temp_out.unlink(missing_ok=True)
            return False

        os.replace(str(temp_out), video_path)
        log.info("Successfully muxed %s -> now has %d Arabic subtitle(s).", vp.name, new_ar_count)
        return True


def trigger_jellyfin_refresh(cfg: dict) -> None:
    url = cfg.get("jellyfin_url", "").rstrip("/")
    api_key = cfg.get("jellyfin_api_key", "").strip()
    if not url or not api_key:
        return
    headers = {"Authorization": f'MediaBrowser Token="{api_key}"'}
    try:
        r = requests.post(f"{url}/Library/Refresh", headers=headers, timeout=5)
        if r.status_code not in (200, 204):
            log.debug("Jellyfin refresh returned HTTP %s", r.status_code)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Main Processing Loop
# ---------------------------------------------------------------------------
def parse_video_metadata(video_path: str) -> dict:
    vp = Path(video_path)
    info = dict(guessit(vp.name))
    if not info.get("title"):
        # Fallback to parent or grandparent folder if filename is just S01E01.mkv
        for p in (vp.parent, vp.parent.parent):
            if str(p) in WATCH_DIRS or not p.name:
                break
            p_info = guessit(p.name)
            if p_info.get("title") and not re.match(r"^season\s*\d+$", str(p_info["title"]), re.I):
                info["title"] = p_info["title"]
                if not info.get("year") and p_info.get("year"):
                    info["year"] = p_info["year"]
                break
    return info


def process_video(video_path: str, cfg: dict, conn: sqlite3.Connection, subsource: SubSourceClient) -> None:
    target = int(cfg.get("target_arabic_subs", TARGET_ARABIC_SUBS))
    st = os.stat(video_path)
    if should_skip_file(conn, video_path, st.st_size, st.st_mtime, target):
        return

    # Stability check: ensure file is not actively being uploaded/downloaded
    time.sleep(STABILITY_WAIT_SEC)
    if not os.path.exists(video_path):
        return
    st2 = os.stat(video_path)
    if st2.st_size != st.st_size or abs(st2.st_mtime - st.st_mtime) > 0.5:
        log.info("File still changing, deferring: %s", os.path.basename(video_path))
        return
    # Extra stall guard for uploads without .part suffix
    if time.time() - st2.st_mtime < 12:
        time.sleep(5)
        if not os.path.exists(video_path):
            return
        st3 = os.stat(video_path)
        if st3.st_size != st2.st_size or abs(st3.st_mtime - st2.st_mtime) > 0.5:
            log.info("File still changing after stall check, deferring: %s", os.path.basename(video_path))
            return
        st2 = st3

    probe = probe_streams(video_path)
    if not probe:
        return

    total_subs, arabic_count = count_embedded_subtitles(probe)
    if arabic_count >= target:
        record_file_state(conn, video_path, st2.st_size, st2.st_mtime, arabic_count, "complete")
        return

    needed = target - arabic_count
    log.info("Processing %s (embedded Arabic: %d/%d)", os.path.basename(video_path), arabic_count, target)

    info = parse_video_metadata(video_path)
    is_episode = info.get("type") == "episode"
    title = info.get("title")
    year = info.get("year")
    season = info.get("season")
    episode = info.get("episode")
    if isinstance(episode, list):
        episode = episode[0] if episode else None

    collected: List[Tuple[str, str, bytes]] = []
    seen_hashes: set = set()
    seen_fingerprints: set = set()
    near_dups: List[Tuple[str, str, bytes]] = []

    # 1. Local sidecar subtitles
    for item in collect_local_arabic_subs(video_path, seen_hashes, needed - len(collected)):
        seen_fingerprints.add(dialogue_fingerprint(item[2]))
        collected.append(item)

    # 2. SubSource API
    if len(collected) < needed and title and cfg.get("subsource_api_key"):
        movie_id = subsource.search_movie_id(title, is_episode, year, season)
        if movie_id:
            candidates = subsource.list_arabic_subtitles(movie_id)
            scored = []
            for c in candidates:
                sc = score_sub_candidate(c, info, is_episode, season, episode)
                if sc > -500:
                    scored.append((sc, c))
            scored.sort(key=lambda x: x[0], reverse=True)

            for _, cand in scored:
                if len(collected) >= needed:
                    break
                sid = cand.get("subtitleId")
                if not sid:
                    continue
                raw_dl = subsource.download_subtitle(sid)
                if not raw_dl:
                    continue
                extracted = extract_sub_from_archive(raw_dl, is_episode, season, episode)
                if not extracted:
                    continue
                fname, sub_ext, utf8_bytes = extracted
                h = content_hash(utf8_bytes)
                if h in seen_hashes:
                    continue
                if not is_valid_sub_for_ffmpeg(utf8_bytes, sub_ext):
                    log.debug("Skipping invalid subtitle %s (%s)", sid, fname)
                    continue
                seen_hashes.add(h)
                rel_info = cand.get("releaseInfo") or [fname]
                label = f"SubSource - {rel_info[0]}" if rel_info else "SubSource"
                fp = dialogue_fingerprint(utf8_bytes)
                if fp in seen_fingerprints:
                    near_dups.append((label, sub_ext, utf8_bytes))
                else:
                    seen_fingerprints.add(fp)
                    collected.append((label, sub_ext, utf8_bytes))

    # 3. Fallback providers via subliminal_patch
    if len(collected) < needed:
        for item in fetch_fallback_subliminal(video_path, seen_hashes, needed - len(collected)):
            fp = dialogue_fingerprint(item[2])
            if fp in seen_fingerprints:
                near_dups.append(item)
            else:
                seen_fingerprints.add(fp)
                collected.append(item)

    # 4. Fill remaining slots with re-timed/near-duplicate variants only if needed
    while len(collected) < needed and near_dups:
        collected.append(near_dups.pop(0))

    if not collected:
        log.info("No new Arabic subtitles found for %s (will retry later)", os.path.basename(video_path))
        record_file_state(conn, video_path, st2.st_size, st2.st_mtime, arabic_count, "partial")
        return

    ok = mux_subtitles(video_path, collected, total_subs, arabic_count)
    if ok:
        new_st = os.stat(video_path)
        final_count = arabic_count + len(collected)
        status = "complete" if final_count >= target else "partial"
        record_file_state(conn, video_path, new_st.st_size, new_st.st_mtime, final_count, status)
        trigger_jellyfin_refresh(cfg)
    else:
        record_file_state(conn, video_path, st2.st_size, st2.st_mtime, arabic_count, "error")


def scan_once(cfg: dict, conn: sqlite3.Connection, subsource: SubSourceClient) -> None:
    for base_dir in WATCH_DIRS:
        if not os.path.isdir(base_dir):
            continue
        for root, _, files in os.walk(base_dir):
            for fname in sorted(files):
                lower = fname.lower()
                if any(pat in lower for pat in IGNORE_PATTERNS):
                    continue
                if os.path.splitext(lower)[1] not in VIDEO_EXTS:
                    continue
                full_path = os.path.join(root, fname)
                try:
                    process_video(full_path, cfg, conn, subsource)
                except Exception as exc:
                    log.exception("Error processing %s: %s", full_path, exc)


def cleanup_cache() -> None:
    now = time.time()
    for p in CACHE_DIR.glob("subsource_*.bin"):
        try:
            if now - p.stat().st_mtime > ZIP_CACHE_TTL_SEC:
                p.unlink(missing_ok=True)
        except Exception:
            pass


def cleanup_orphan_temp_files() -> None:
    for base_dir in WATCH_DIRS:
        if not os.path.isdir(base_dir):
            continue
        for root, _, files in os.walk(base_dir):
            for fname in files:
                if fname.startswith(".submux_"):
                    orphan = os.path.join(root, fname)
                    try:
                        os.remove(orphan)
                        log.info("Removed stale temp file: %s", fname)
                    except Exception:
                        pass


def acquire_singleton_lock():
    lf = open(LOCK_FILE, "a+", encoding="utf-8")
    try:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lf.close()
        return None
    lf.seek(0)
    lf.truncate()
    lf.write(f"{os.getpid()}\n")
    lf.flush()
    return lf


def main() -> None:
    lock_fh = acquire_singleton_lock()
    if not lock_fh:
        log.warning("Another sub_automux instance is already running; exiting.")
        sys.exit(0)
    log.info("=== Starting sub_automux daemon (pid=%d, target=%d Arabic subs) ===", os.getpid(), TARGET_ARABIC_SUBS)
    cleanup_orphan_temp_files()
    conn = init_db()
    subsource: Optional[SubSourceClient] = None
    last_api_key: Optional[str] = None
    try:
        while True:
            cfg = load_config()
            api_key = cfg.get("subsource_api_key", "")
            if subsource is None or api_key != last_api_key:
                if subsource is not None:
                    subsource.close()
                subsource = SubSourceClient(api_key)
                last_api_key = api_key
            try:
                scan_once(cfg, conn, subsource)
                cleanup_cache()
            except Exception as exc:
                log.exception("Scan cycle error: %s", exc)
            time.sleep(SCAN_INTERVAL_SEC)
    finally:
        if subsource is not None:
            subsource.close()
        conn.close()


if __name__ == "__main__":
    main()
