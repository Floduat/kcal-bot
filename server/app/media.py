"""Turning voice and video into something Claude can read."""
import asyncio
import functools
import glob
import os
import subprocess
import tempfile

from . import config

_asr = None


def _model():
    global _asr
    if _asr is None:
        import tinyasr

        _asr = tinyasr.Model(config.ASR_MODEL, threads=config.ASR_THREADS)
    return _asr


def _transcribe(path: str) -> str:
    # Decode anything Telegram sends (ogg/opus, mp4, ...) to 16 kHz mono first.
    fd, wav = tempfile.mkstemp(suffix=".wav")
    os.close(fd)
    try:
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", path, "-vn", "-ac", "1", "-ar", "16000", wav],
            check=True,
        )
        return _model().transcribe(wav, language=config.ASR_LANGUAGES or None).text.strip()
    finally:
        os.remove(wav)


async def transcribe(path: str) -> str:
    return await asyncio.to_thread(_transcribe, path)


def _has_audio(path: str) -> bool:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
         "stream=index", "-of", "csv=p=0", path],
        capture_output=True, text=True,
    )
    return bool(out.stdout.strip())


def _duration(path: str) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", path],
        capture_output=True, text=True,
    )
    try:
        return float(out.stdout.strip())
    except ValueError:
        return 0.0


def _frames(path: str, count: int) -> list[bytes]:
    """Evenly spaced JPEG frames, long side 1280."""
    dur = _duration(path) or 1.0
    tmp = tempfile.mkdtemp()
    fps = count / dur
    subprocess.run(
        ["ffmpeg", "-v", "error", "-i", path, "-vf",
         f"fps={fps},scale='if(gt(iw,ih),min(1280,iw),-2)':'if(gt(iw,ih),-2,min(1280,ih))'",
         "-frames:v", str(count), "-q:v", "4", os.path.join(tmp, "f%02d.jpg")],
        check=True,
    )
    frames = []
    for f in sorted(glob.glob(os.path.join(tmp, "*.jpg"))):
        with open(f, "rb") as fh:
            frames.append(fh.read())
        os.remove(f)
    os.rmdir(tmp)
    return frames


async def video(path: str, count: int = 6) -> tuple[list[bytes], str]:
    """Returns (frames, transcript of the audio track or "")."""
    frames = await asyncio.to_thread(functools.partial(_frames, path, count))
    text = ""
    if await asyncio.to_thread(_has_audio, path):
        text = await transcribe(path)
    return frames, text
