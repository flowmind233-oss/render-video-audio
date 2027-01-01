#!/usr/bin/env python3
"""
Aplikasi Render Video + Audio dengan Auto Lirik.

- Pilih 1 atau banyak video + 1 file audio.
- Video diacak (shuffle) dan diulang dalam siklus acak baru sampai
  total durasinya menutupi panjang audio, lalu dipotong tepat
  sepanjang audio. Video yang sama tidak muncul dua kali berturut-turut
  bila ada lebih dari 1 video.
- Setelan speed / slow motion, transisi di setiap sambungan video
  (crossfade, fade hitam/putih, geser, wipe, dll.), seamless loop
  bila bahan hanya 1 video (crossfade ujung-ke-awal atau ping-pong),
  spectrum bar opsional, dan efek salju/hujan opsional — masing-masing
  dengan setelan opacity.
- Auto lirik: vokal pada audio dideteksi dengan faster-whisper
  (model diunduh sekali saat pertama dipakai), hasilnya bisa diedit
  dulu, lalu dibakar (burn-in) ke video dengan gaya karaoke per kata
  bila memakai hasil deteksi langsung.
- Render memakai FFmpeg (harus ada di PATH).

Jalankan GUI :  python render_app.py
Jalankan CLI :  python render_app.py --cli --videos a.mp4 b.mp4 \
                    --audio lagu.mp3 --output hasil.mp4 --auto-lyrics
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import zlib
from dataclasses import dataclass, field
from pathlib import Path

# .exe windowed (tanpa console): stdout/stderr bisa None, print() akan
# crash. Alihkan ke devnull agar mode CLI tetap jalan di dalam .exe.
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

APP_NAME = "Render Video + Audio (Auto Lirik)"
RESOLUTIONS = {
    "1920x1080 (Full HD)": (1920, 1080),
    "1280x720 (HD)": (1280, 720),
    "3840x2160 (4K)": (3840, 2160),
    "1080x1920 (Vertikal / Shorts)": (1080, 1920),
    "Asli video pertama": None,
}
WHISPER_MODELS = ["tiny", "base", "small", "medium"]
LANGUAGES = {"Otomatis": None, "Indonesia": "id", "Inggris": "en"}
TRANSITIONS = {
    "Tanpa transisi (potong langsung)": "none",
    "Crossfade (larut)": "fade",
    "Fade hitam": "fadeblack",
    "Fade putih": "fadewhite",
    "Geser kiri": "slideleft",
    "Geser kanan": "slideright",
    "Wipe kiri": "wipeleft",
    "Lingkaran membuka": "circleopen",
    "Larut piksel": "pixelize",
}
SEAMLESS_MODES = {
    "Mati": "none",
    "Crossfade ujung-ke-awal": "crossfade",
    "Ping-pong (maju-mundur)": "pingpong",
}
SPECTRUM_STYLES = {
    "Mati": "none",
    "Spectrum bar warna": "cqt",
    "Spectrum bar putih": "bars",
    "Gelombang (waveform)": "waves",
}


# ----------------------------------------------------------------------------
# Util FFmpeg / ffprobe
# ----------------------------------------------------------------------------

def _prefer_bundled_ffmpeg() -> None:
    """Versi .exe: pakai ffmpeg.exe di folder aplikasi bila ada."""
    candidates = []
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent)
    candidates.append(Path(__file__).resolve().parent)
    for folder in candidates:
        if (folder / "ffmpeg.exe").is_file() or \
                (folder / "ffmpeg").is_file():
            os.environ["PATH"] = str(folder) + os.pathsep + \
                os.environ.get("PATH", "")
            return


_prefer_bundled_ffmpeg()


def require_ffmpeg() -> None:
    for tool in ("ffmpeg", "ffprobe"):
        if shutil.which(tool) is None:
            raise RuntimeError(
                f"{tool} tidak ditemukan di PATH. Install FFmpeg dulu, "
                "lalu tutup dan buka lagi aplikasinya."
            )


def probe(path: str) -> dict:
    cmd = [
        "ffprobe", "-v", "error", "-show_format", "-show_streams",
        "-of", "json", str(path),
    ]
    out = subprocess.run(cmd, capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"Gagal membaca file: {path}\n{out.stderr.strip()}")
    return json.loads(out.stdout)


def probe_duration(path: str) -> float:
    info = probe(path)
    dur = float(info.get("format", {}).get("duration") or 0)
    if dur <= 0:
        for stream in info.get("streams", []):
            if stream.get("duration"):
                dur = max(dur, float(stream["duration"]))
    if dur <= 0:
        raise RuntimeError(f"Durasi tidak terbaca: {path}")
    return dur


def probe_video_size(path: str) -> tuple[int, int]:
    info = probe(path)
    for stream in info.get("streams", []):
        if stream.get("codec_type") == "video" and stream.get("width"):
            return int(stream["width"]), int(stream["height"])
    raise RuntimeError(f"Tidak ada stream video di: {path}")


# ----------------------------------------------------------------------------
# Urutan video acak
# ----------------------------------------------------------------------------

@dataclass
class Clip:
    path: str
    duration: float
    use: float = 0.0  # detik yang dipakai (klip terakhir bisa terpotong)


def build_sequence(
    videos: list[str], durations: dict[str, float], target: float,
    rng: random.Random, transition_duration: float = 0.0,
) -> list[Clip]:
    """Acak video dalam siklus; ulangi siklus acak baru sampai >= target.

    Video yang sama tidak bersebelahan bila ada lebih dari 1 video.
    Klip terakhir ditandai `use` lebih pendek agar total tepat = target.
    Bila ada transisi, tiap sambungan tumpang tindih selama
    `transition_duration`, jadi total efektif =
    sum(use) - (jumlah klip - 1) * transition_duration = target.
    """
    if not videos:
        raise ValueError("Belum ada video dipilih.")
    trans = max(0.0, transition_duration)
    sequence: list[Clip] = []
    effective = 0.0  # durasi hasil setelah dikurangi tumpang tindih transisi
    last: str | None = None
    while effective < target:
        cycle = list(videos)
        rng.shuffle(cycle)
        if len(cycle) > 1 and last is not None and cycle[0] == last:
            cycle[0], cycle[1] = cycle[1], cycle[0]
        for path in cycle:
            if effective >= target:
                break
            dur = durations[path]
            # Menambah klip ini menambah satu sambungan transisi,
            # kecuali klip pertama.
            overlap = trans if sequence else 0.0
            needed = target - effective + overlap
            use = min(dur, needed)
            if sequence and use < 0.25 and sequence[-1].use < \
                    sequence[-1].duration:
                # Sisa terlalu pendek untuk klip baru: panjangkan klip
                # sebelumnya saja agar sambungan terakhir tidak janggal.
                extra = min(needed - overlap,
                            sequence[-1].duration - sequence[-1].use)
                sequence[-1].use += extra
                effective += extra
                if effective >= target:
                    break
                continue
            sequence.append(Clip(path=path, duration=dur, use=use))
            effective += use - overlap
            last = path
    return sequence


# ----------------------------------------------------------------------------
# Lirik: struktur, SRT, ASS (karaoke)
# ----------------------------------------------------------------------------

@dataclass
class Word:
    start: float
    end: float
    text: str


@dataclass
class LyricLine:
    start: float
    end: float
    text: str
    words: list[Word] = field(default_factory=list)


def _srt_time(seconds: float) -> str:
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def lines_to_srt(lines: list[LyricLine]) -> str:
    blocks = []
    for i, line in enumerate(lines, 1):
        blocks.append(
            f"{i}\n{_srt_time(line.start)} --> {_srt_time(line.end)}\n{line.text}\n"
        )
    return "\n".join(blocks)


_SRT_TIME_RE = re.compile(
    r"(\d+):(\d+):(\d+)[,.](\d+)\s*-->\s*(\d+):(\d+):(\d+)[,.](\d+)"
)


def parse_srt(text: str) -> list[LyricLine]:
    lines: list[LyricLine] = []
    for block in re.split(r"\n\s*\n", text.strip()):
        m = _SRT_TIME_RE.search(block)
        if not m:
            continue
        g = [int(x) for x in m.groups()]
        start = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000
        end = g[4] * 3600 + g[5] * 60 + g[6] + g[7] / 1000
        body = block[m.end():].strip()
        body = re.sub(r"<[^>]+>", "", body).replace("\n", " ").strip()
        if body and end > start:
            lines.append(LyricLine(start=start, end=end, text=body))
    lines.sort(key=lambda l: l.start)
    return lines


def _ass_time(seconds: float) -> str:
    cs = int(round(seconds * 100))
    h, cs = divmod(cs, 360_000)
    m, cs = divmod(cs, 6_000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _ass_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "(").replace("}", ")")


def _ass_color(hex_rgb: str) -> str:
    """'#RRGGBB' -> '&H00BBGGRR' (format warna ASS)."""
    h = hex_rgb.lstrip("#")
    if len(h) != 6:
        h = "FFFFFF"
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H00{b}{g}{r}".upper()


LYRIC_POSITIONS = {"Bawah": 2, "Tengah": 5, "Atas": 8}
WATERMARK_POSITIONS = {
    "Kanan atas": "top-right", "Kiri atas": "top-left",
    "Kanan bawah": "bottom-right", "Kiri bawah": "bottom-left",
}


def lines_to_ass(
    lines: list[LyricLine], width: int, height: int,
    font_size: int | None = None, font_scale: float = 1.0,
    position: str = "bottom", text_color: str = "#FFFFFF",
    highlight_color: str = "#FFFF00",
    title: str = "", title_duration: float = 5.0,
    title_position: str = "middle",
) -> str:
    """ASS karaoke per kata + judul lagu opsional di awal video."""
    if font_size is None:
        font_size = max(20, round(height * 0.05 * font_scale))
    title_size = max(28, round(height * 0.075 * font_scale))
    margin_v = max(30, round(height * 0.06))
    align = {"bottom": 2, "middle": 5, "top": 8}.get(position, 2)
    title_align = {"bottom": 2, "middle": 5, "top": 8}.get(
        title_position, 5)
    header = f"""[Script Info]
Title: Auto Lirik
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Lirik,Arial,{font_size},{_ass_color(highlight_color)},{_ass_color(text_color)},&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,3,1,{align},40,40,{margin_v},1
Style: Judul,Arial,{title_size},{_ass_color(text_color)},{_ass_color(text_color)},&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,4,2,{title_align},60,60,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    if title.strip() and title_duration > 0:
        title_text = _ass_escape(title.strip()).replace("\\n", "\\N")
        events.append(
            f"Dialogue: 1,{_ass_time(0)},{_ass_time(title_duration)},"
            f"Judul,,0,0,0,,{{\\fad(500,500)}}{title_text}")
    for line in lines:
        if line.words:
            parts = []
            cursor = line.start
            for word in line.words:
                gap_cs = max(0, round((word.start - cursor) * 100))
                if gap_cs > 0:
                    parts.append(f"{{\\k{gap_cs}}}")
                dur_cs = max(1, round((word.end - word.start) * 100))
                parts.append(f"{{\\k{dur_cs}}}{_ass_escape(word.text.strip())} ")
                cursor = word.end
            text = "".join(parts).strip()
        else:
            # Tanpa timing kata: warna teks polos (highlight khusus karaoke)
            text = f"{{\\1c{_ass_color(text_color)}&}}" + _ass_escape(line.text)
        events.append(
            f"Dialogue: 0,{_ass_time(line.start)},{_ass_time(line.end)},"
            f"Lirik,,0,0,0,,{text}"
        )
    return header + "\n".join(events) + "\n"


def group_words_into_lines(words: list[Word]) -> list[LyricLine]:
    """Kelompokkan kata menjadi baris lirik yang enak dibaca."""
    lines: list[LyricLine] = []
    current: list[Word] = []

    def flush() -> None:
        if current:
            lines.append(LyricLine(
                start=current[0].start,
                end=current[-1].end,
                text=" ".join(w.text.strip() for w in current).strip(),
                words=list(current),
            ))
            current.clear()

    for word in words:
        if current:
            gap = word.start - current[-1].end
            span = word.end - current[0].start
            if gap > 0.9 or span > 4.5 or len(current) >= 7:
                flush()
        current.append(word)
    flush()
    return [l for l in lines if l.text]


# ----------------------------------------------------------------------------
# Deteksi lirik otomatis (faster-whisper)
# ----------------------------------------------------------------------------

def detect_lyrics(
    audio_path: str, language: str | None, model_name: str,
    log=lambda msg: None,
) -> list[LyricLine]:
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise RuntimeError(
            "faster-whisper belum terinstall. Jalankan install.bat sekali "
            "(atau: pip install faster-whisper), lalu coba lagi."
        ) from exc

    log(f"Memuat model Whisper '{model_name}' "
        "(unduhan pertama bisa beberapa ratus MB, sekali saja)...")
    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    log("Mendeteksi lirik dari audio...")
    # Decode via FFmpeg ke PCM 16 kHz mono: menghindari decoder bawaan
    # faster-whisper (PyAV) yang kadang tidak kompatibel antar versi.
    require_ffmpeg()
    import numpy as np

    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(Path(audio_path).resolve()),
         "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError(
            "Gagal membaca audio untuk deteksi lirik:\n"
            + proc.stderr.decode(errors="replace")[-500:])
    audio = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32)
    audio /= 32768.0
    segments, info = model.transcribe(
        audio,
        language=language,
        beam_size=5,
        word_timestamps=True,
        # VAD dimatikan: filter suara ucapan membuang vokal nyanyian
        # yang bercampur musik (terbukti saat pengujian).
        vad_filter=False,
        condition_on_previous_text=False,
    )
    log(f"Bahasa terdeteksi: {info.language} "
        f"({info.language_probability:.0%})")
    words: list[Word] = []
    for segment in segments:
        # Ambang longgar: segmen nyanyian sering bernilai tinggi di sini.
        if getattr(segment, "no_speech_prob", 0) > 0.95:
            continue
        for w in segment.words or []:
            text = w.word.strip()
            if text:
                words.append(Word(start=w.start, end=w.end, text=text))
    lines = group_words_into_lines(words)
    # Buang pengulangan identik berturut-turut (halusinasi umum pada
    # bagian instrumental); pengulangan chorus yang berjarak tetap aman.
    deduped: list[LyricLine] = []
    for line in lines:
        key = re.sub(r"[^a-z0-9 ]", "", line.text.lower()).strip()
        prev_key = (re.sub(r"[^a-z0-9 ]", "", deduped[-1].text.lower()).strip()
                    if deduped else None)
        if key and key == prev_key:
            continue
        deduped.append(line)
    lines = deduped
    log(f"Lirik terdeteksi: {len(lines)} baris.")
    if not lines:
        log("Tidak ada vokal/lirik terdeteksi (mungkin instrumental).")
    return lines


# ----------------------------------------------------------------------------
# Render
# ----------------------------------------------------------------------------

class RenderCancelled(Exception):
    pass


def _run_ffmpeg(
    cmd: list[str], log, progress=None, total: float | None = None,
    cancel: threading.Event | None = None, cwd: str | None = None,
) -> None:
    proc = subprocess.Popen(
        cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1,
    )
    tail: list[str] = []
    assert proc.stdout is not None
    for raw in proc.stdout:
        line = raw.strip()
        if cancel is not None and cancel.is_set():
            proc.terminate()
            proc.wait()
            raise RenderCancelled()
        if line.startswith("out_time_ms=") and progress and total:
            try:
                done = int(line.split("=", 1)[1]) / 1_000_000
                progress(min(1.0, done / total))
            except ValueError:
                pass
        elif line and not line.startswith(("frame=", "fps=", "bitrate=",
                                            "total_size=", "out_time",
                                            "dup_frames=", "drop_frames=",
                                            "speed=", "progress=")):
            tail.append(line)
            tail = tail[-30:]
    proc.wait()
    if proc.returncode != 0:
        raise RuntimeError("FFmpeg gagal:\n" + "\n".join(tail[-12:]))


# ----------------------------------------------------------------------------
# Efek salju / hujan: lapisan PNG transparan digambar sendiri (stdlib saja),
# lalu digerakkan turun oleh FFmpeg (scroll + overlay). Opacity diatur
# lewat colorchannelmixer pada alpha lapisan.
# ----------------------------------------------------------------------------

def _write_png_rgba(path: Path, width: int, height: int,
                    pixels: bytearray) -> None:
    raw = b"".join(
        b"\x00" + bytes(pixels[y * width * 4:(y + 1) * width * 4])
        for y in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height,
                                        8, 6, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw, 6))
           + chunk(b"IEND", b""))
    path.write_bytes(png)


def make_effect_overlay(kind: str, width: int, height: int,
                        out: Path, seed: int = 7) -> Path:
    """PNG transparan setinggi 2x layar berisi salju atau hujan."""
    canvas_h = height * 2
    scale = max(0.6, height / 1080)
    rng = random.Random(seed if kind == "snow" else seed + 4)
    px = bytearray(width * canvas_h * 4)

    def put(x: int, y: int, rgb: tuple[int, int, int], alpha: int) -> None:
        i = ((y % canvas_h) * width + (x % width)) * 4
        if alpha > px[i + 3]:
            px[i:i + 4] = bytes((*rgb, alpha))

    if kind == "snow":
        for _ in range(int(width * canvas_h / 2600)):
            cx, cy = rng.randrange(width), rng.randrange(canvas_h)
            r = max(1, round(rng.choice((1, 1, 2, 2, 3, 4)) * scale))
            alpha = rng.randint(110, 255)
            for dy in range(-r, r + 1):
                for dx in range(-r, r + 1):
                    if dx * dx + dy * dy <= r * r:
                        put(cx + dx, cy + dy, (255, 255, 255), alpha)
    else:  # rain
        for _ in range(int(width * canvas_h / 3200)):
            x, y = rng.randrange(width), rng.randrange(canvas_h)
            length = round(rng.randint(28, 80) * scale)
            alpha = rng.randint(70, 180)
            thick = 2 if scale >= 1 else 1
            for t in range(length):
                xx = int(x + t * 0.15)
                for dx in range(thick):
                    put(xx + dx, y + t, (210, 225, 255), alpha)
    _write_png_rgba(out, width, canvas_h, px)
    return out


# ----------------------------------------------------------------------------
# Seamless loop (1 video) & transisi antar sambungan
# ----------------------------------------------------------------------------

def make_seamless_unit(src: Path, duration: float, mode: str,
                       loop_crossfade: float, tmpdir: Path,
                       preset: str, crf: int, log, cancel) -> Path:
    """Buat satu unit loop mulus dari satu video ternormalisasi."""
    dst = tmpdir / "loop-unit.mp4"
    encode = ["-an", "-r", "30", "-c:v", "libx264", "-preset", preset,
              "-crf", str(crf), "-pix_fmt", "yuv420p", str(dst)]
    if mode == "pingpong":
        if duration > 120:
            log("Peringatan: ping-pong video panjang memakai memori besar.")
        graph = ("[0:v]split[a][b];[b]reverse[r];"
                 "[a][r]concat=n=2:v=1:a=0,format=yuv420p[v]")
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src),
               "-filter_complex", graph, "-map", "[v]", *encode]
    else:  # crossfade ujung ke awal
        t = min(loop_crossfade, duration / 3)
        if t < 0.1:
            raise ValueError("Video terlalu pendek untuk seamless crossfade.")
        offset = duration - 2 * t
        graph = (f"[0:v]split[a][b];"
                 f"[a]trim=start={t:.3f},setpts=PTS-STARTPTS[main];"
                 f"[b]trim=end={t:.3f},setpts=PTS-STARTPTS[head];"
                 f"[main][head]xfade=transition=fade:duration={t:.3f}"
                 f":offset={offset:.3f},format=yuv420p[v]")
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src),
               "-filter_complex", graph, "-map", "[v]", *encode]
    log(f"Membuat seamless loop ({mode})...")
    _run_ffmpeg(cmd, log, cancel=cancel)
    return dst


def _join_group(items: list[tuple[Path, float]], transition: str,
                trans_dur: float, dst: Path, preset: str, crf: int,
                log, cancel) -> None:
    """Sambung <=24 klip dengan transisi xfade di tiap sambungan."""
    cmd = ["ffmpeg", "-y", "-v", "error"]
    for path, use in items:
        cmd += ["-t", f"{use:.3f}", "-i", str(path)]
    if len(items) == 1:
        cmd += ["-map", "0:v:0"]
    else:
        parts = []
        label = "0:v"
        elapsed = items[0][1]
        for i in range(1, len(items)):
            offset = elapsed - trans_dur
            out_label = f"x{i}"
            parts.append(
                f"[{label}][{i}:v]xfade=transition={transition}"
                f":duration={trans_dur:.3f}:offset={offset:.3f}[{out_label}]")
            label = out_label
            elapsed += items[i][1] - trans_dur
        cmd += ["-filter_complex", ";".join(parts), "-map", f"[{label}]"]
    cmd += ["-an", "-r", "30", "-c:v", "libx264", "-preset", preset,
            "-crf", str(crf), "-pix_fmt", "yuv420p", str(dst)]
    _run_ffmpeg(cmd, log, cancel=cancel)


def join_with_transitions(items: list[tuple[Path, float]], transition: str,
                          trans_dur: float, tmpdir: Path, preset: str,
                          crf: int, log, cancel, depth: int = 0) -> Path:
    """Sambung semua klip; kelompok besar diproses bertahap (chunk)."""
    if len(items) <= 24:
        dst = tmpdir / f"joined-{depth}-final.mp4"
        _join_group(items, transition, trans_dur, dst, preset, crf,
                    log, cancel)
        return dst
    segments: list[tuple[Path, float]] = []
    chunks = [items[i:i + 24] for i in range(0, len(items), 24)]
    for idx, chunk in enumerate(chunks):
        dst = tmpdir / f"joined-{depth}-{idx:03d}.mp4"
        log(f"Transisi: menyambung kelompok {idx + 1}/{len(chunks)}...")
        _join_group(chunk, transition, trans_dur, dst, preset, crf,
                    log, cancel)
        seg_dur = sum(use for _, use in chunk) - (len(chunk) - 1) * trans_dur
        segments.append((dst, seg_dur))
    return join_with_transitions(segments, transition, trans_dur, tmpdir,
                                 preset, crf, log, cancel, depth + 1)


def render(
    videos: list[str],
    audio: str,
    output: str,
    resolution: tuple[int, int] | None = (1920, 1080),
    lyric_lines: list[LyricLine] | None = None,
    fade_out_audio: bool = False,
    speed: float = 1.0,
    transition: str = "none",
    transition_duration: float = 0.5,
    seamless: str = "none",
    loop_crossfade: float = 1.0,
    spectrum: str = "none",
    spectrum_opacity: float = 0.85,
    spectrum_height: float = 0.16,
    snow: bool = False,
    snow_opacity: float = 0.9,
    rain: bool = False,
    rain_opacity: float = 0.7,
    lyric_font_scale: float = 1.0,
    lyric_position: str = "bottom",
    lyric_color: str = "#FFFFFF",
    lyric_highlight: str = "#FFFF00",
    title: str = "",
    title_duration: float = 5.0,
    title_position: str = "middle",
    watermark: str = "",
    watermark_opacity: float = 0.8,
    watermark_position: str = "top-right",
    watermark_size: float = 0.12,
    preset: str = "veryfast",
    crf: int = 18,
    seed: int | None = None,
    log=lambda msg: None,
    progress=lambda frac: None,
    cancel: threading.Event | None = None,
) -> dict:
    require_ffmpeg()
    if not videos:
        raise ValueError("Pilih minimal 1 video.")
    # Path absolut: render final berjalan dari folder sementara
    videos = [str(Path(v).resolve()) for v in videos]
    audio = str(Path(audio).resolve())
    output = str(Path(output).resolve())
    for path in [*videos, audio]:
        if not Path(path).is_file():
            raise ValueError(f"File tidak ditemukan: {path}")

    if speed <= 0:
        raise ValueError("Speed harus lebih dari 0.")
    audio_dur = probe_duration(audio)
    if resolution is None:
        w, h = probe_video_size(videos[0])
        resolution = (w - w % 2, h - h % 2)
    width, height = resolution
    unique_videos = list(dict.fromkeys(videos))
    use_seamless = seamless != "none" and len(unique_videos) == 1
    if seamless != "none" and not use_seamless:
        log("Seamless loop hanya untuk 1 video; diabaikan karena "
            f"ada {len(unique_videos)} video.")
    # Seamless loop sudah mulus di sambungan: transisi tidak dipakai.
    trans_dur = 0.0
    if transition != "none" and not use_seamless:
        trans_dur = max(0.05, transition_duration)

    out_path = Path(output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    sequence: list[Clip] = []

    with tempfile.TemporaryDirectory(prefix="render-video-audio-") as tmp:
        tmpdir = Path(tmp)
        # 1) Normalisasi tiap video unik sekali (resolusi/fps/codec sama,
        #    termasuk speed / slow motion)
        normalized: dict[str, Path] = {}
        vf = (f"scale={width}:{height}:force_original_aspect_ratio=increase,"
              f"crop={width}:{height},setpts=PTS/{speed:.4f},"
              f"fps=30,format=yuv420p")
        for i, src in enumerate(unique_videos):
            dst = tmpdir / f"norm-{i:03d}.mp4"
            log(f"Menyiapkan video {i + 1}/{len(unique_videos)}: "
                f"{Path(src).name}"
                + (f" (speed {speed:g}x)" if speed != 1.0 else ""))
            _run_ffmpeg(
                ["ffmpeg", "-y", "-v", "error", "-i", src, "-an",
                 "-vf", vf, "-r", "30", "-c:v", "libx264",
                 "-preset", preset, "-crf", str(crf), str(dst)],
                log, cancel=cancel,
            )
            normalized[src] = dst

        # 2) Seamless loop bila hanya 1 video
        durations = {v: probe_duration(str(normalized[v]))
                     for v in unique_videos}
        if use_seamless:
            src = unique_videos[0]
            unit = make_seamless_unit(
                normalized[src], durations[src], seamless, loop_crossfade,
                tmpdir, preset, crf, log, cancel)
            normalized[src] = unit
            durations[src] = probe_duration(str(unit))

        # Transisi tidak boleh lebih panjang dari klip terpendek
        if trans_dur:
            shortest = min(durations.values())
            if trans_dur > shortest * 0.45:
                trans_dur = max(0.05, shortest * 0.45)
                log(f"Durasi transisi disesuaikan jadi {trans_dur:.2f} "
                    "detik (klip terpendek "
                    f"{shortest:.1f} detik).")

        # 3) Urutan acak sampai sepanjang audio
        rng = random.Random(seed)
        sequence = build_sequence(unique_videos, durations, audio_dur, rng,
                                  transition_duration=trans_dur)
        log(f"Audio {audio_dur:.1f} detik | {len(unique_videos)} video "
            f"sumber | urutan acak {len(sequence)} klip | "
            f"output {width}x{height}")
        log("Urutan: "
            + " → ".join(Path(c.path).name for c in sequence[:20])
            + (" → ..." if len(sequence) > 20 else ""))

        # 4) Sambung klip: dengan transisi, atau concat biasa
        cmd = ["ffmpeg", "-y", "-v", "error", "-progress", "pipe:1"]
        if trans_dur and len(sequence) > 1:
            log(f"Menyambung {len(sequence)} klip dengan transisi "
                f"{transition} {trans_dur:.2f} detik...")
            joined = join_with_transitions(
                [(normalized[c.path], c.use) for c in sequence],
                transition, trans_dur, tmpdir, preset, crf, log, cancel)
            cmd += ["-i", str(joined)]
        else:
            list_file = tmpdir / "concat.txt"
            with list_file.open("w", encoding="utf-8") as fh:
                for clip in sequence:
                    fh.write(f"file '{normalized[clip.path]}'\n")
                    if clip.use < clip.duration - 0.01:
                        fh.write(f"outpoint {clip.use:.3f}\n")
            cmd += ["-f", "concat", "-safe", "0", "-i", str(list_file)]
        cmd += ["-i", audio]

        # 5) Lapisan efek salju / hujan (input gambar transparan)
        effect_inputs: list[tuple[int, str, float]] = []
        next_input = 2
        for kind, enabled, opacity in (
                ("snow", snow, snow_opacity), ("rain", rain, rain_opacity)):
            if enabled and opacity > 0:
                png = make_effect_overlay(
                    kind, width, height, tmpdir / f"{kind}.png",
                    seed=seed or 7)
                cmd += ["-loop", "1", "-framerate", "30", "-i", str(png)]
                effect_inputs.append((next_input, kind, opacity))
                next_input += 1
        graph_watermark_input = None
        if watermark and watermark_opacity > 0:
            cmd += ["-loop", "1", "-framerate", "30", "-i",
                    str(Path(watermark).resolve())]
            graph_watermark_input = next_input
            next_input += 1

        # 6) Filter final: efek -> spectrum -> lirik (paling atas)
        graph: list[str] = []
        vlabel = "0:v"
        for idx, kind, opacity in effect_inputs:
            scroll = "v=0.004" if kind == "snow" else "h=0.001:v=0.03"
            graph.append(
                f"[{idx}:v]crop={width}:{height}:0:0,scroll={scroll},"
                f"colorchannelmixer=aa={opacity:.3f}[{kind}]")
            graph.append(
                f"[{vlabel}][{kind}]overlay=0:0:shortest=1[v{kind}]")
            vlabel = f"v{kind}"

        audio_label = "1:a"
        if spectrum != "none" and spectrum_opacity > 0:
            bar_h = max(40, round(height * spectrum_height))
            bar_h -= bar_h % 2
            if spectrum == "cqt":
                spec_filter = (f"showcqt=s={width}x{bar_h}"
                               ":axis_h=0:sono_h=0")
            elif spectrum == "waves":
                spec_filter = (f"showwaves=s={width}x{bar_h}:r=30"
                               ":mode=cline:colors=white")
            else:  # bars
                spec_filter = (f"showfreqs=s={width}x{bar_h}:r=30:mode=bar"
                               ":ascale=log:fscale=log:colors=white")
            graph.append("[1:a]asplit=2[aout][aspec]")
            graph.append(
                f"[aspec]{spec_filter},format=rgba,"
                f"colorchannelmixer=aa={spectrum_opacity:.3f}[spec]")
            graph.append(
                f"[{vlabel}][spec]overlay=0:{height - bar_h}"
                ":shortest=1[vspec]")
            vlabel = "vspec"
            audio_label = "aout"

        # Watermark / logo di sudut (di bawah lirik & judul)
        if watermark and watermark_opacity > 0:
            wm_path = Path(watermark).resolve()
            if not wm_path.is_file():
                raise ValueError(f"File watermark tidak ditemukan: {watermark}")
            # Input watermark ditambahkan lewat cmd sebelum filter dibangun
            # di bawah; indeksnya disimpan di graph_watermark_input.
            wm_w = max(24, round(width * watermark_size))
            wm_w -= wm_w % 2
            margin = max(12, round(width * 0.015))
            pos = {
                "top-right": f"W-w-{margin}:{margin}",
                "top-left": f"{margin}:{margin}",
                "bottom-right": f"W-w-{margin}:H-h-{margin}",
                "bottom-left": f"{margin}:H-h-{margin}",
            }.get(watermark_position, f"W-w-{margin}:{margin}")
            graph.append(
                f"[{graph_watermark_input}:v]scale={wm_w}:-1,format=rgba,"
                f"colorchannelmixer=aa={watermark_opacity:.3f}[wm]")
            graph.append(
                f"[{vlabel}][wm]overlay={pos}:shortest=1[vwm]")
            vlabel = "vwm"

        if lyric_lines or title.strip():
            ass_file = tmpdir / "lyrics.ass"
            ass_file.write_text(
                lines_to_ass(
                    lyric_lines or [], width, height,
                    font_scale=lyric_font_scale, position=lyric_position,
                    text_color=lyric_color,
                    highlight_color=lyric_highlight,
                    title=title, title_duration=title_duration,
                    title_position=title_position),
                encoding="utf-8")
            graph.append(f"[{vlabel}]subtitles=lyrics.ass[vlyric]")
            vlabel = "vlyric"

        if fade_out_audio and audio_dur > 4:
            graph.append(
                f"[{audio_label}]afade=t=out:st={audio_dur - 2:.3f}:d=2"
                "[afinal]")
            audio_label = "afinal"

        graph.append(f"[{vlabel}]format=yuv420p[vfinal]")
        # Label filter dibungkus [], stream input langsung (1:a) tidak.
        audio_map = audio_label if ":" in audio_label else f"[{audio_label}]"
        cmd += ["-filter_complex", ";".join(graph),
                "-map", "[vfinal]", "-map", audio_map,
                "-t", f"{audio_dur:.3f}"]
        cmd += ["-c:v", "libx264", "-preset", preset, "-crf", str(crf),
                "-pix_fmt", "yuv420p", "-r", "30",
                "-c:a", "aac", "-b:a", "192k",
                "-movflags", "+faststart", str(out_path)]
        log("Render final...")
        _run_ffmpeg(cmd, log, progress=progress, total=audio_dur,
                    cancel=cancel, cwd=str(tmpdir))

    # Simpan lirik di samping output agar bisa diedit / dipakai ulang
    saved_lyrics = None
    if lyric_lines:
        srt_path = out_path.with_suffix(".srt")
        srt_path.write_text(lines_to_srt(lyric_lines), encoding="utf-8")
        saved_lyrics = str(srt_path)
        log(f"Lirik disimpan: {srt_path.name}")

    result_dur = probe_duration(str(out_path))
    log(f"Selesai: {out_path} ({result_dur:.1f} detik)")
    progress(1.0)
    return {
        "output": str(out_path),
        "duration": result_dur,
        "audio_duration": audio_dur,
        "clips": len(sequence),
        "lyrics_file": saved_lyrics,
    }


# ----------------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------------

def run_cli(args: argparse.Namespace) -> int:
    resolution = None
    if args.resolution:
        w, h = args.resolution.lower().split("x")
        resolution = (int(w), int(h))

    lyric_lines = None
    if args.lyrics_file:
        lyric_lines = parse_srt(Path(args.lyrics_file).read_text(
            encoding="utf-8-sig"))
        print(f"Lirik dari file: {len(lyric_lines)} baris")
    elif args.auto_lyrics:
        lyric_lines = detect_lyrics(
            args.audio, args.language, args.model, log=print)

    result = render(
        videos=args.videos, audio=args.audio, output=args.output,
        resolution=resolution, lyric_lines=lyric_lines or None,
        fade_out_audio=args.fade_out, seed=args.seed, log=print,
        speed=args.speed, transition=args.transition,
        transition_duration=args.transition_duration,
        seamless=args.seamless, loop_crossfade=args.loop_crossfade,
        spectrum=args.spectrum, spectrum_opacity=args.spectrum_opacity,
        spectrum_height=args.spectrum_height,
        snow=args.snow, snow_opacity=args.snow_opacity,
        rain=args.rain, rain_opacity=args.rain_opacity,
        lyric_font_scale=args.lyric_font_scale,
        lyric_position=args.lyric_position, lyric_color=args.lyric_color,
        lyric_highlight=args.lyric_highlight, title=args.title,
        title_duration=args.title_duration,
        title_position=args.title_position, watermark=args.watermark,
        watermark_opacity=args.watermark_opacity,
        watermark_position=args.watermark_position,
        watermark_size=args.watermark_size,
        progress=lambda f: print(f"\rRender {f:.0%}", end="", flush=True),
    )
    print(f"\nOK: {result['output']} | {result['duration']:.1f}s | "
          f"{result['clips']} klip")
    return 0


# ----------------------------------------------------------------------------
# GUI (Tkinter)
# ----------------------------------------------------------------------------

def run_gui() -> int:
    import queue
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    root = tk.Tk()
    root.title(APP_NAME)
    root.geometry("920x980")
    root.minsize(760, 700)

    videos: list[str] = []
    detected_lines: list[LyricLine] = []
    cancel_event = threading.Event()
    messages: queue.Queue = queue.Queue()

    def log(msg: str) -> None:
        messages.put(("log", msg))

    # --- Video ---
    frame_v = ttk.LabelFrame(root, text="1. Video (boleh banyak, akan diacak)")
    frame_v.pack(fill="x", padx=10, pady=(10, 4))
    listbox = tk.Listbox(frame_v, height=5)
    listbox.pack(fill="x", padx=8, pady=6)

    def refresh_list() -> None:
        listbox.delete(0, "end")
        for v in videos:
            listbox.insert("end", v)

    def add_videos() -> None:
        paths = filedialog.askopenfilenames(
            title="Pilih video",
            filetypes=[("Video", "*.mp4 *.mov *.mkv *.webm *.avi"),
                       ("Semua file", "*.*")])
        for p in paths:
            if p not in videos:
                videos.append(p)
        refresh_list()

    def remove_selected() -> None:
        for idx in reversed(listbox.curselection()):
            videos.pop(idx)
        refresh_list()

    row = ttk.Frame(frame_v)
    row.pack(fill="x", padx=8, pady=(0, 8))
    ttk.Button(row, text="Tambah Video...", command=add_videos).pack(side="left")
    ttk.Button(row, text="Hapus Terpilih",
               command=remove_selected).pack(side="left", padx=6)
    ttk.Button(row, text="Bersihkan",
               command=lambda: (videos.clear(), refresh_list())).pack(side="left")

    # --- Audio & output ---
    frame_a = ttk.LabelFrame(root, text="2. Audio & Output")
    frame_a.pack(fill="x", padx=10, pady=4)
    audio_var = tk.StringVar()
    output_var = tk.StringVar()

    def pick_audio() -> None:
        p = filedialog.askopenfilename(
            title="Pilih audio",
            filetypes=[("Audio", "*.mp3 *.wav *.m4a *.flac *.ogg"),
                       ("Semua file", "*.*")])
        if p:
            audio_var.set(p)
            if not output_var.get():
                output_var.set(str(Path(p).with_suffix(".mp4")))

    def pick_output() -> None:
        p = filedialog.asksaveasfilename(
            title="Simpan hasil render", defaultextension=".mp4",
            filetypes=[("MP4", "*.mp4")])
        if p:
            output_var.set(p)

    for label, var, cmd in (("Audio:", audio_var, pick_audio),
                            ("Output MP4:", output_var, pick_output)):
        r = ttk.Frame(frame_a)
        r.pack(fill="x", padx=8, pady=4)
        ttk.Label(r, text=label, width=12).pack(side="left")
        ttk.Entry(r, textvariable=var).pack(side="left", fill="x", expand=True)
        ttk.Button(r, text="Pilih...", command=cmd).pack(side="left", padx=6)

    r = ttk.Frame(frame_a)
    r.pack(fill="x", padx=8, pady=(2, 8))
    ttk.Label(r, text="Resolusi:").pack(side="left")
    res_var = tk.StringVar(value="1920x1080 (Full HD)")
    ttk.Combobox(r, textvariable=res_var, values=list(RESOLUTIONS),
                 state="readonly", width=28).pack(side="left", padx=6)
    fade_var = tk.BooleanVar(value=False)
    ttk.Checkbutton(r, text="Fade out audio 2 detik di akhir",
                    variable=fade_var).pack(side="left", padx=10)

    # --- Setelan video: speed, transisi, seamless loop ---
    frame_s = ttk.LabelFrame(
        root, text="3. Setelan Video (speed, transisi, seamless loop)")
    frame_s.pack(fill="x", padx=10, pady=4)
    r = ttk.Frame(frame_s)
    r.pack(fill="x", padx=8, pady=6)
    ttk.Label(r, text="Speed / slow motion:").pack(side="left")
    speed_var = tk.StringVar(value="1.0")
    ttk.Combobox(r, textvariable=speed_var, width=7,
                 values=["0.25", "0.5", "0.75", "1.0", "1.25", "1.5", "2.0"]
                 ).pack(side="left", padx=6)
    ttk.Label(r, text="x  (0.5 = slow motion, 2 = 2x lebih cepat)"
              ).pack(side="left")
    r = ttk.Frame(frame_s)
    r.pack(fill="x", padx=8, pady=2)
    ttk.Label(r, text="Transisi sambungan:").pack(side="left")
    trans_var = tk.StringVar(value="Crossfade (larut)")
    ttk.Combobox(r, textvariable=trans_var, values=list(TRANSITIONS),
                 state="readonly", width=34).pack(side="left", padx=6)
    ttk.Label(r, text="Durasi:").pack(side="left", padx=(8, 2))
    trans_dur_var = tk.DoubleVar(value=0.5)
    ttk.Spinbox(r, from_=0.1, to=2.0, increment=0.1, width=6,
                textvariable=trans_dur_var).pack(side="left")
    ttk.Label(r, text="detik").pack(side="left", padx=4)
    r = ttk.Frame(frame_s)
    r.pack(fill="x", padx=8, pady=(2, 8))
    ttk.Label(r, text="Seamless loop (1 video):").pack(side="left")
    seamless_var = tk.StringVar(value="Crossfade ujung-ke-awal")
    ttk.Combobox(r, textvariable=seamless_var, values=list(SEAMLESS_MODES),
                 state="readonly", width=28).pack(side="left", padx=6)
    ttk.Label(r, text="Crossfade loop:").pack(side="left", padx=(8, 2))
    loop_cf_var = tk.DoubleVar(value=1.0)
    ttk.Spinbox(r, from_=0.2, to=3.0, increment=0.1, width=6,
                textvariable=loop_cf_var).pack(side="left")
    ttk.Label(r, text="detik").pack(side="left", padx=4)

    # --- Efek & spectrum (opsional) ---
    frame_e = ttk.LabelFrame(root, text="4. Efek & Spectrum (opsional)")
    frame_e.pack(fill="x", padx=10, pady=4)

    def opacity_slider(parent, label, var, lo=0.0, hi=1.0):
        ttk.Label(parent, text=label).pack(side="left")
        pct = ttk.Label(parent, width=5)
        scale = ttk.Scale(parent, from_=lo, to=hi, variable=var,
                          length=110,
                          command=lambda v: pct.config(
                              text=f"{float(v):.0%}"))
        scale.pack(side="left", padx=4)
        pct.config(text=f"{var.get():.0%}")
        pct.pack(side="left", padx=(0, 10))

    r = ttk.Frame(frame_e)
    r.pack(fill="x", padx=8, pady=6)
    ttk.Label(r, text="Spectrum bar:").pack(side="left")
    spectrum_var = tk.StringVar(value="Mati")
    ttk.Combobox(r, textvariable=spectrum_var, values=list(SPECTRUM_STYLES),
                 state="readonly", width=24).pack(side="left", padx=6)
    spectrum_op_var = tk.DoubleVar(value=0.85)
    opacity_slider(r, "Opacity:", spectrum_op_var)
    spectrum_h_var = tk.DoubleVar(value=0.16)
    opacity_slider(r, "Tinggi layar:", spectrum_h_var)
    r = ttk.Frame(frame_e)
    r.pack(fill="x", padx=8, pady=(2, 8))
    snow_var = tk.BooleanVar(value=False)
    ttk.Checkbutton(r, text="Efek salju", variable=snow_var).pack(side="left")
    snow_op_var = tk.DoubleVar(value=0.9)
    opacity_slider(r, "Opacity salju:", snow_op_var)
    rain_var = tk.BooleanVar(value=False)
    ttk.Checkbutton(r, text="Efek hujan", variable=rain_var).pack(
        side="left", padx=(6, 0))
    rain_op_var = tk.DoubleVar(value=0.7)
    opacity_slider(r, "Opacity hujan:", rain_op_var)

    # --- Lirik ---
    frame_l = ttk.LabelFrame(
        root, text="5. Auto Lirik, Judul & Watermark")
    frame_l.pack(fill="both", expand=True, padx=10, pady=4)
    r = ttk.Frame(frame_l)
    r.pack(fill="x", padx=8, pady=6)
    auto_var = tk.BooleanVar(value=True)
    ttk.Checkbutton(r, text="Tambahkan lirik ke video",
                    variable=auto_var).pack(side="left")
    ttk.Label(r, text="Bahasa:").pack(side="left", padx=(14, 2))
    lang_var = tk.StringVar(value="Otomatis")
    ttk.Combobox(r, textvariable=lang_var, values=list(LANGUAGES),
                 state="readonly", width=12).pack(side="left")
    ttk.Label(r, text="Model:").pack(side="left", padx=(10, 2))
    model_var = tk.StringVar(value="small")
    ttk.Combobox(r, textvariable=model_var, values=WHISPER_MODELS,
                 state="readonly", width=9).pack(side="left")
    detect_btn = ttk.Button(r, text="Deteksi Lirik Dulu")
    detect_btn.pack(side="left", padx=12)

    # Gaya lirik: ukuran, posisi, warna teks & highlight
    from tkinter import colorchooser

    def color_button(parent, label, var):
        ttk.Label(parent, text=label).pack(side="left")
        btn = tk.Button(parent, width=4, bg=var.get(),
                        activebackground=var.get())

        def pick():
            _, hex_color = colorchooser.askcolor(
                color=var.get(), title=label, parent=root)
            if hex_color:
                var.set(hex_color.upper())
                btn.config(bg=hex_color, activebackground=hex_color)

        btn.config(command=pick)
        btn.pack(side="left", padx=(4, 12))
        return btn

    r = ttk.Frame(frame_l)
    r.pack(fill="x", padx=8, pady=2)
    ttk.Label(r, text="Ukuran lirik:").pack(side="left")
    lyric_font_var = tk.DoubleVar(value=1.0)
    opacity_slider(r, "", lyric_font_var, lo=0.5, hi=1.6)
    ttk.Label(r, text="Posisi lirik:").pack(side="left")
    lyric_pos_var = tk.StringVar(value="Bawah")
    ttk.Combobox(r, textvariable=lyric_pos_var, values=list(LYRIC_POSITIONS),
                 state="readonly", width=9).pack(side="left", padx=(4, 12))
    lyric_color_var = tk.StringVar(value="#FFFFFF")
    color_button(r, "Warna teks:", lyric_color_var)
    lyric_hl_var = tk.StringVar(value="#FFFF00")
    color_button(r, "Highlight karaoke:", lyric_hl_var)

    # Judul lagu di awal video
    r = ttk.Frame(frame_l)
    r.pack(fill="x", padx=8, pady=2)
    ttk.Label(r, text="Judul di awal:").pack(side="left")
    title_var = tk.StringVar()
    ttk.Entry(r, textvariable=title_var).pack(
        side="left", fill="x", expand=True, padx=6)
    ttk.Label(r, text="Durasi:").pack(side="left")
    title_dur_var = tk.DoubleVar(value=5.0)
    ttk.Spinbox(r, from_=1.0, to=30.0, increment=1.0, width=5,
                textvariable=title_dur_var).pack(side="left", padx=4)
    ttk.Label(r, text="detik  Posisi:").pack(side="left")
    title_pos_var = tk.StringVar(value="Tengah")
    ttk.Combobox(r, textvariable=title_pos_var, values=list(LYRIC_POSITIONS),
                 state="readonly", width=9).pack(side="left", padx=4)

    # Watermark / logo
    r = ttk.Frame(frame_l)
    r.pack(fill="x", padx=8, pady=2)
    ttk.Label(r, text="Watermark PNG:").pack(side="left")
    watermark_var = tk.StringVar()
    ttk.Entry(r, textvariable=watermark_var).pack(
        side="left", fill="x", expand=True, padx=6)

    def pick_watermark():
        p = filedialog.askopenfilename(
            title="Pilih logo / watermark",
            filetypes=[("Gambar", "*.png *.jpg *.jpeg *.webp"),
                       ("Semua file", "*.*")])
        if p:
            watermark_var.set(p)

    ttk.Button(r, text="Pilih...", command=pick_watermark).pack(side="left")
    ttk.Button(r, text="Kosongkan",
               command=lambda: watermark_var.set("")).pack(
                   side="left", padx=4)
    r = ttk.Frame(frame_l)
    r.pack(fill="x", padx=8, pady=(2, 6))
    ttk.Label(r, text="Posisi watermark:").pack(side="left")
    wm_pos_var = tk.StringVar(value="Kanan atas")
    ttk.Combobox(r, textvariable=wm_pos_var,
                 values=list(WATERMARK_POSITIONS), state="readonly",
                 width=14).pack(side="left", padx=(4, 12))
    wm_op_var = tk.DoubleVar(value=0.8)
    opacity_slider(r, "Opacity:", wm_op_var)
    wm_size_var = tk.DoubleVar(value=0.12)
    opacity_slider(r, "Lebar layar:", wm_size_var)
    ttk.Label(frame_l,
              text="Hasil deteksi tampil di bawah dan bisa diedit sebelum "
                   "render. Kosongkan bila tidak ingin lirik dari teks ini."
              ).pack(anchor="w", padx=8)
    lyric_text = tk.Text(frame_l, height=6, wrap="word")
    lyric_text.pack(fill="both", expand=True, padx=8, pady=6)

    # --- Render & log ---
    frame_r = ttk.Frame(root)
    frame_r.pack(fill="x", padx=10, pady=6)
    render_btn = ttk.Button(frame_r, text="RENDER")
    render_btn.pack(side="left")
    cancel_btn = ttk.Button(frame_r, text="Batalkan", state="disabled")
    cancel_btn.pack(side="left", padx=6)
    progress_bar = ttk.Progressbar(frame_r, maximum=1.0)
    progress_bar.pack(side="left", fill="x", expand=True, padx=8)

    log_text = tk.Text(root, height=7, wrap="word", state="disabled")
    log_text.pack(fill="x", padx=10, pady=(0, 10))

    def set_busy(busy: bool) -> None:
        render_btn.config(state="disabled" if busy else "normal")
        detect_btn.config(state="disabled" if busy else "normal")
        cancel_btn.config(state="normal" if busy else "disabled")

    def poll() -> None:
        try:
            while True:
                kind, payload = messages.get_nowait()
                if kind == "log":
                    log_text.config(state="normal")
                    log_text.insert("end", str(payload) + "\n")
                    log_text.see("end")
                    log_text.config(state="disabled")
                elif kind == "progress":
                    progress_bar["value"] = payload
                elif kind == "lyrics":
                    detected_lines.clear()
                    detected_lines.extend(payload)
                    lyric_text.delete("1.0", "end")
                    lyric_text.insert("1.0", lines_to_srt(payload))
                elif kind == "done":
                    set_busy(False)
                    messagebox.showinfo(APP_NAME, str(payload))
                elif kind == "error":
                    set_busy(False)
                    messagebox.showerror(APP_NAME, str(payload))
        except queue.Empty:
            pass
        root.after(150, poll)

    def validate() -> bool:
        if not videos:
            messagebox.showwarning(APP_NAME, "Pilih minimal 1 video.")
            return False
        if not audio_var.get() or not Path(audio_var.get()).is_file():
            messagebox.showwarning(APP_NAME, "Pilih file audio yang valid.")
            return False
        if not output_var.get():
            messagebox.showwarning(APP_NAME, "Tentukan file output MP4.")
            return False
        return True

    def do_detect() -> None:
        if not audio_var.get() or not Path(audio_var.get()).is_file():
            messagebox.showwarning(APP_NAME, "Pilih file audio dulu.")
            return
        set_busy(True)
        cancel_event.clear()

        def work() -> None:
            try:
                lines = detect_lyrics(
                    audio_var.get(), LANGUAGES[lang_var.get()],
                    model_var.get(), log=log)
                messages.put(("lyrics", lines))
                messages.put(("done",
                              f"Lirik terdeteksi: {len(lines)} baris.\n"
                              "Periksa/edit di kotak lirik, lalu RENDER."))
            except Exception as exc:  # noqa: BLE001 - tampilkan ke user
                messages.put(("error", str(exc)))

        threading.Thread(target=work, daemon=True).start()

    def do_render() -> None:
        if not validate():
            return
        set_busy(True)
        cancel_event.clear()
        progress_bar["value"] = 0
        edited = lyric_text.get("1.0", "end").strip()
        use_auto = auto_var.get()
        audio = audio_var.get()
        output = output_var.get()
        resolution = RESOLUTIONS[res_var.get()]
        fade = fade_var.get()
        lang = LANGUAGES[lang_var.get()]
        model = model_var.get()
        vids = list(videos)
        try:
            speed = float(speed_var.get().replace(",", "."))
            if speed <= 0:
                raise ValueError
        except ValueError:
            set_busy(False)
            messagebox.showwarning(
                APP_NAME, "Speed harus angka lebih dari 0, cth. 0.5 atau 1.5")
            return
        settings = dict(
            speed=speed,
            transition=TRANSITIONS[trans_var.get()],
            transition_duration=float(trans_dur_var.get()),
            seamless=SEAMLESS_MODES[seamless_var.get()],
            loop_crossfade=float(loop_cf_var.get()),
            spectrum=SPECTRUM_STYLES[spectrum_var.get()],
            spectrum_opacity=float(spectrum_op_var.get()),
            spectrum_height=float(spectrum_h_var.get()),
            snow=snow_var.get(), snow_opacity=float(snow_op_var.get()),
            rain=rain_var.get(), rain_opacity=float(rain_op_var.get()),
            lyric_font_scale=float(lyric_font_var.get()),
            lyric_position={"Bawah": "bottom", "Tengah": "middle",
                            "Atas": "top"}[lyric_pos_var.get()],
            lyric_color=lyric_color_var.get(),
            lyric_highlight=lyric_hl_var.get(),
            title=title_var.get(),
            title_duration=float(title_dur_var.get()),
            title_position={"Bawah": "bottom", "Tengah": "middle",
                            "Atas": "top"}[title_pos_var.get()],
            watermark=watermark_var.get(),
            watermark_opacity=float(wm_op_var.get()),
            watermark_position=WATERMARK_POSITIONS[wm_pos_var.get()],
            watermark_size=float(wm_size_var.get()),
        )
        # Bila teks lirik sama persis dengan hasil deteksi, pakai timing
        # per kata (karaoke). Bila diedit, pakai teks editan per baris.
        same_as_detected = bool(detected_lines) and \
            edited == lines_to_srt(detected_lines).strip()

        def work() -> None:
            try:
                lines = None
                if use_auto:
                    if same_as_detected:
                        lines = list(detected_lines)
                    elif edited:
                        lines = parse_srt(edited)
                    else:
                        lines = detect_lyrics(audio, lang, model, log=log)
                result = render(
                    videos=vids, audio=audio, output=output,
                    resolution=resolution, lyric_lines=lines or None,
                    fade_out_audio=fade, log=log,
                    progress=lambda f: messages.put(("progress", f)),
                    cancel=cancel_event, **settings,
                )
                messages.put(("done",
                              f"Render selesai:\n{result['output']}\n"
                              f"Durasi {result['duration']:.1f} detik, "
                              f"{result['clips']} klip video."))
            except RenderCancelled:
                messages.put(("error", "Render dibatalkan."))
            except Exception as exc:  # noqa: BLE001
                messages.put(("error", str(exc)))

        threading.Thread(target=work, daemon=True).start()

    detect_btn.config(command=do_detect)
    render_btn.config(command=do_render)
    cancel_btn.config(command=cancel_event.set)
    log("Siap. Pilih video + audio, lalu RENDER. "
        "Video diacak & diulang sampai sepanjang audio.")
    root.after(150, poll)
    root.mainloop()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument("--cli", action="store_true",
                        help="Mode command-line (tanpa GUI)")
    parser.add_argument("--videos", nargs="+", default=[])
    parser.add_argument("--audio")
    parser.add_argument("--output")
    parser.add_argument("--resolution", help="cth. 1920x1080 (default itu)")
    parser.add_argument("--auto-lyrics", action="store_true")
    parser.add_argument("--lyrics-file", help="File .srt siap pakai")
    parser.add_argument("--language", default=None,
                        help="id / en / kosong = otomatis")
    parser.add_argument("--model", default="small",
                        choices=WHISPER_MODELS)
    parser.add_argument("--fade-out", action="store_true")
    parser.add_argument("--speed", type=float, default=1.0,
                        help="Kecepatan video, cth. 0.5 = slow motion")
    parser.add_argument("--transition", default="none",
                        choices=list(TRANSITIONS.values()))
    parser.add_argument("--transition-duration", type=float, default=0.5)
    parser.add_argument("--seamless", default="none",
                        choices=list(SEAMLESS_MODES.values()),
                        help="Seamless loop bila hanya 1 video")
    parser.add_argument("--loop-crossfade", type=float, default=1.0)
    parser.add_argument("--spectrum", default="none",
                        choices=list(SPECTRUM_STYLES.values()))
    parser.add_argument("--spectrum-opacity", type=float, default=0.85)
    parser.add_argument("--spectrum-height", type=float, default=0.16,
                        help="Tinggi spectrum sebagai fraksi layar")
    parser.add_argument("--snow", action="store_true")
    parser.add_argument("--snow-opacity", type=float, default=0.9)
    parser.add_argument("--rain", action="store_true")
    parser.add_argument("--rain-opacity", type=float, default=0.7)
    parser.add_argument("--lyric-font-scale", type=float, default=1.0)
    parser.add_argument("--lyric-position", default="bottom",
                        choices=["bottom", "middle", "top"])
    parser.add_argument("--lyric-color", default="#FFFFFF")
    parser.add_argument("--lyric-highlight", default="#FFFF00")
    parser.add_argument("--title", default="",
                        help="Judul lagu tampil di awal video")
    parser.add_argument("--title-duration", type=float, default=5.0)
    parser.add_argument("--title-position", default="middle",
                        choices=["bottom", "middle", "top"])
    parser.add_argument("--watermark", default="",
                        help="File logo PNG transparan")
    parser.add_argument("--watermark-opacity", type=float, default=0.8)
    parser.add_argument("--watermark-position", default="top-right",
                        choices=list(WATERMARK_POSITIONS.values()))
    parser.add_argument("--watermark-size", type=float, default=0.12,
                        help="Lebar watermark sebagai fraksi layar")
    parser.add_argument("--seed", type=int, default=None,
                        help="Seed acak (kosong = acak tiap render)")
    args = parser.parse_args()

    if args.cli:
        if not args.videos or not args.audio or not args.output:
            parser.error("--cli butuh --videos, --audio, dan --output")
        try:
            return run_cli(args)
        except Exception:
            # .exe windowed tidak punya console: simpan error ke file
            # agar bisa dibaca (render-error.log di folder kerja).
            import traceback

            try:
                Path("render-error.log").write_text(
                    traceback.format_exc(), encoding="utf-8")
            except OSError:
                pass
            raise
    return run_gui()


if __name__ == "__main__":
    sys.exit(main())
