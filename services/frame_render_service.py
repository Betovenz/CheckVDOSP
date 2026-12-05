"""
Frame-by-frame video render (page 2 export + page 3 batch).

The browser used to play the clips in real time and record the canvas. When Chrome is
covered / minimized / busy it shows new video pictures only a few times a second, so the
recording stuttered. Now:
  1. clip_frames(): ffmpeg decodes exactly the frames a cut needs and streams them as JPEGs
  2. the browser draws each output frame (clip + template + header + subtitles)
  3. FrameJob: the browser sends the finished frames back, ffmpeg encodes them to H.264 and
     muxes the voice-over. Every frame is drawn, nothing depends on playback timing.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Dict, Iterator, Optional

from services.video_studio_service import get_ffmpeg_binary

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
JOB_MAX_AGE = 30 * 60


def clip_frames(path: Path, start: float, dur: float, fps: int, width: int) -> Iterator[bytes]:
    """Concatenated JPEG frames of `path` from `start` for `dur` seconds (clip loops if short)."""
    fps = 60 if int(fps) == 60 else 30
    width = max(160, min(1080, int(width))) // 2 * 2
    cmd = [
        get_ffmpeg_binary(),
        "-hide_banner",
        "-loglevel", "error",
        "-stream_loop", "-1",
        "-ss", f"{max(0.0, float(start)):.3f}",
        "-i", str(path),
        "-t", f"{max(0.1, min(float(dur), 900.0)):.3f}",
        "-an",
        "-vf", f"fps={fps},scale={width}:-2:flags=bicubic,format=yuvj420p",
        "-f", "image2pipe",
        "-c:v", "mjpeg",
        "-q:v", "3",
        "pipe:1",
    ]
    proc = subprocess.Popen(
        cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=_NO_WINDOW
    )
    try:
        while True:
            chunk = proc.stdout.read(256 * 1024)
            if not chunk:
                break
            yield chunk
    finally:
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=5)
        except Exception:
            pass


class FrameJob:
    """codec="h264": the browser sends an H.264 Annex-B stream (WebCodecs VideoEncoder), copied
    as is. codec="mjpeg": the browser sends JPEG frames, ffmpeg encodes them (fallback)."""

    def __init__(self, fps: int, codec: str = "mjpeg"):
        self.id = uuid.uuid4().hex
        self.fps = 60 if int(fps) == 60 else 30
        self.codec = "h264" if codec == "h264" else "mjpeg"
        self.dir = tempfile.mkdtemp(prefix="frame_render_")
        self.video = os.path.join(self.dir, "video.mp4")
        self.created = time.time()
        self.frames_bytes = 0
        self._err = open(os.path.join(self.dir, "ffmpeg.log"), "wb")
        if self.codec == "h264":
            enc = [
                "-fflags", "+genpts",
                "-r", str(self.fps),
                "-f", "h264",
                "-i", "pipe:0",
                "-c:v", "copy",
            ]
        else:
            enc = [
                "-f", "image2pipe",
                "-c:v", "mjpeg",
                "-framerate", str(self.fps),
                "-i", "pipe:0",
                "-c:v", "libx264",
                "-crf", "18",
                "-preset", "faster",
                "-pix_fmt", "yuv420p",
                "-r", str(self.fps),
            ]
        self.proc = subprocess.Popen(
            [get_ffmpeg_binary(), "-y", "-loglevel", "error", *enc, self.video],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=self._err,
            creationflags=_NO_WINDOW,
        )
        self.lock = threading.Lock()

    def write(self, data: bytes) -> None:
        with self.lock:
            if self.proc.poll() is not None:
                raise RuntimeError("ตัวเข้ารหัสวิดีโอหยุดทำงาน")
            self.proc.stdin.write(data)
            self.frames_bytes += len(data)

    def _log(self) -> str:
        try:
            self._err.flush()
            with open(os.path.join(self.dir, "ffmpeg.log"), "rb") as f:
                return f.read()[-400:].decode("utf-8", "ignore").strip()
        except Exception:
            return ""

    def finish(self, audio_path: Optional[str], duration: float) -> str:
        """Close the frame stream, mux the voice. Returns the final MP4 path (inside self.dir)."""
        with self.lock:
            try:
                self.proc.stdin.close()
            except Exception:
                pass
            self.proc.wait(timeout=600)
        if self.proc.returncode != 0 or not os.path.exists(self.video) or os.path.getsize(self.video) == 0:
            raise RuntimeError(f"เข้ารหัสวิดีโอไม่สำเร็จ {self._log()}")
        out = os.path.join(self.dir, "final.mp4")
        ff = get_ffmpeg_binary()
        if audio_path:
            cmd = [
                ff, "-y", "-loglevel", "error",
                "-i", self.video,
                "-i", audio_path,
                "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "copy",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                "-af", "aresample=async=1000",
                "-t", f"{max(0.1, float(duration)):.3f}",
                "-movflags", "+faststart",
                out,
            ]
        else:
            cmd = [ff, "-y", "-loglevel", "error", "-i", self.video, "-c", "copy", "-movflags", "+faststart", out]
        proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=300, creationflags=_NO_WINDOW)
        if proc.returncode != 0 or not os.path.exists(out):
            if audio_path:  # voice file unreadable: still deliver the picture
                return self.finish_without_audio()
            raise RuntimeError(f"รวมเสียงไม่สำเร็จ {proc.stderr.decode('utf-8', 'ignore')[-300:]}")
        return out

    def finish_without_audio(self) -> str:
        out = os.path.join(self.dir, "final.mp4")
        subprocess.run(
            [get_ffmpeg_binary(), "-y", "-loglevel", "error", "-i", self.video, "-c", "copy", "-movflags", "+faststart", out],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300, creationflags=_NO_WINDOW,
        )
        return out

    def close(self) -> None:
        try:
            if self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait(timeout=5)
        except Exception:
            pass
        try:
            self._err.close()
        except Exception:
            pass
        shutil.rmtree(self.dir, ignore_errors=True)


_jobs: Dict[str, FrameJob] = {}
_jobs_lock = threading.Lock()


def start_job(fps: int, codec: str = "mjpeg") -> FrameJob:
    now = time.time()
    with _jobs_lock:
        for jid, job in list(_jobs.items()):
            if now - job.created > JOB_MAX_AGE:
                _jobs.pop(jid, None)
                job.close()
        job = FrameJob(fps, codec)
        _jobs[job.id] = job
        return job


def get_job(job_id: str) -> Optional[FrameJob]:
    with _jobs_lock:
        return _jobs.get(job_id)


def drop_job(job_id: str) -> None:
    with _jobs_lock:
        job = _jobs.pop(job_id, None)
    if job:
        job.close()
