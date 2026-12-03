from __future__ import annotations

import json
from pathlib import Path
import statistics
import subprocess
from typing import Any, NamedTuple

import cv2

from app.models import FramingMode

FaceBox = tuple[float, float, float, float]
_YUNET_CACHE_PATH = Path.home() / ".cache" / "podclip" / "face_detection_yunet_2023mar.onnx"


class FramingDecision(NamedTuple):
    """Suggested framing mode and normalized horizontal crop center."""

    suggested_mode: FramingMode
    auto_crop_x: float


def _even(value: int) -> int:
    return max(2, value - (value % 2))


def _escape_filter_path(path_text: str) -> str:
    return path_text.replace("\\", "/").replace("'", r"\'")


def get_video_dimensions(video_path: Path) -> tuple[int, int]:
    """Return (width, height) via ffprobe, falling back to (1920, 1080)."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height",
        "-of",
        "json",
        str(video_path),
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode != 0:
            return (1920, 1080)
        payload = json.loads(proc.stdout)
        for stream in payload.get("streams", []):
            width = int(stream.get("width") or 0)
            height = int(stream.get("height") or 0)
            if width > 0 and height > 0:
                return (width, height)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        pass
    return (1920, 1080)


def compute_framing_decision(
    frames_faces: list[list[FaceBox]],
    frame_width: int,
    frame_height: int,
) -> FramingDecision:
    """Choose static framing mode and clamped auto_crop_x from per-frame face boxes."""
    non_empty = [faces for faces in frames_faces if faces]
    if not non_empty or frame_width <= 0 or frame_height <= 0:
        return FramingDecision("center", 0.5)

    crop_ratio = min(1.0, (frame_height * 9 / 16) / frame_width)

    wide_multi_frames = sum(
        1
        for faces in non_empty
        if len(faces) >= 2
        and (max(x + w / 2.0 for x, _, w, _ in faces) - min(x - w / 2.0 for x, _, w, _ in faces))
        > crop_ratio
    )
    if wide_multi_frames >= max(1, len(non_empty) // 2):
        return FramingDecision("blur_fit", 0.5)

    frame_centers = [sum(x for x, _, _, _ in faces) / len(faces) for faces in non_empty]
    if len(frame_centers) >= 2:
        ordered = sorted(frame_centers)
        # Ignore a single noisy outlier frame when >= 4 frames have detections.
        spread = ordered[-1] - ordered[0] if len(ordered) <= 3 else ordered[-2] - ordered[1]
        if spread > crop_ratio:
            return FramingDecision("blur_fit", 0.5)

    median_x = float(statistics.median(frame_centers))
    half_crop = crop_ratio / 2.0
    clamped_x = max(half_crop, min(1.0 - half_crop, median_x))
    return FramingDecision("auto", clamped_x)


def _load_haar_cascade() -> Any | None:
    cascade_cls = getattr(cv2, "CascadeClassifier", None)
    if cascade_cls is None:
        return None
    haarcascades_dir = getattr(getattr(cv2, "data", None), "haarcascades", "")
    cascade_path = Path(haarcascades_dir) / "haarcascade_frontalface_default.xml" if haarcascades_dir else Path("haarcascade_frontalface_default.xml")
    try:
        cascade = cascade_cls(str(cascade_path))
    except cv2.error:
        return None
    return None if cascade.empty() else cascade


def _detect_faces_haar(cascade: Any, frame: Any) -> list[FaceBox]:
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape[:2]
    if w > 960:
        gray = cv2.resize(gray, (960, max(1, round(h * 960 / w))))
    det_h, det_w = gray.shape[:2]
    min_side = max(24, min(det_w, det_h) // 16)
    detections = cascade.detectMultiScale(
        gray,
        scaleFactor=1.1,
        minNeighbors=5,
        minSize=(min_side, min_side),
    )
    return [
        (
            (float(x) + float(fw) / 2.0) / det_w,
            (float(y) + float(fh) / 2.0) / det_h,
            float(fw) / det_w,
            float(fh) / det_h,
        )
        for (x, y, fw, fh) in detections
    ]


def _detect_faces_yunet(frame: Any) -> list[FaceBox] | None:
    yunet_cls = getattr(cv2, "FaceDetectorYN", None)
    if yunet_cls is None or not _YUNET_CACHE_PATH.exists():
        return None
    h, w = frame.shape[:2]
    resized = cv2.resize(frame, (640, max(1, round(h * 640 / w)))) if w > 640 else frame
    det_h, det_w = resized.shape[:2]
    detector = yunet_cls.create(str(_YUNET_CACHE_PATH), "", (det_w, det_h), 0.6, 0.3, 5000)
    _, faces = detector.detect(resized)
    if faces is None:
        return []
    return [
        (
            (float(row[0]) + float(row[2]) / 2.0) / det_w,
            (float(row[1]) + float(row[3]) / 2.0) / det_h,
            float(row[2]) / det_w,
            float(row[3]) / det_h,
        )
        for row in faces
    ]


def detect_clip_framing(
    video_path: Path,
    trim_start_sec: float,
    trim_end_sec: float,
    sample_count: int = 8,
) -> FramingDecision:
    """Sample frames inside [trim_start_sec, trim_end_sec] and classify static framing."""
    if sample_count <= 0:
        return FramingDecision("center", 0.5)

    cascade = _load_haar_cascade()
    has_yunet = getattr(cv2, "FaceDetectorYN", None) is not None and _YUNET_CACHE_PATH.exists()
    if cascade is None and not has_yunet:
        return FramingDecision("center", 0.5)

    cap = cv2.VideoCapture(str(video_path))
    frames_faces: list[list[FaceBox]] = []
    frame_width = 0
    frame_height = 0
    try:
        if not cap.isOpened():
            return FramingDecision("center", 0.5)

        frame_width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        frame_height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
        if frame_width <= 0 or frame_height <= 0:
            frame_width, frame_height = get_video_dimensions(video_path)

        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        frame_count = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0)
        duration = frame_count / fps if fps > 0 and frame_count > 0 else 0.0

        start = max(0.0, float(trim_start_sec))
        end = float(trim_end_sec)
        if duration > 0:
            start = min(start, duration)
            end = min(end, duration)

        if end <= start:
            timestamps = [start]
        else:
            timestamps = [
                start + (end - start) * (i + 0.5) / sample_count
                for i in range(sample_count)
            ]

        for ts in timestamps:
            cap.set(cv2.CAP_PROP_POS_MSEC, ts * 1000.0)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue

            if cascade is not None:
                frames_faces.append(_detect_faces_haar(cascade, frame))
            else:
                yunet_boxes = _detect_faces_yunet(frame)
                if yunet_boxes is not None:
                    frames_faces.append(yunet_boxes)
    finally:
        cap.release()

    return compute_framing_decision(frames_faces, frame_width, frame_height)


def build_ffmpeg_filter_complex(
    framing_mode: FramingMode,
    auto_crop_x: float,
    source_width: int,
    source_height: int,
    ass_filename: str | None = None,
) -> str:
    """Build a complete -filter_complex graph consuming [0:v] and producing [vout]."""
    if source_width <= 0 or source_height <= 0:
        raise ValueError("source_width and source_height must be positive")

    ass_suffix = f",ass='{_escape_filter_path(ass_filename)}'" if ass_filename else ""
    is_narrow = source_width * 16 < source_height * 9

    if framing_mode == "blur_fit":
        fg_scale = "scale=-2:1920[fg]" if is_narrow else "scale=1080:-2[fg]"
        return (
            "[0:v]split=2[bg_src][fg_src];"
            "[bg_src]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=20:5[bg];"
            f"[fg_src]{fg_scale};"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2{ass_suffix}[vout]"
        )

    if framing_mode not in ("auto", "left", "center", "right"):
        raise ValueError(f"Unsupported framing_mode: {framing_mode}")

    if is_narrow:
        return (
            "[0:v]scale=1080:1920:force_original_aspect_ratio=decrease,"
            f"pad=1080:1920:(ow-iw)/2:(oh-ih)/2{ass_suffix}[vout]"
        )

    crop_w = _even(min(source_width, round(source_height * 9 / 16)))
    crop_h = _even(source_height)
    max_x = max(0, source_width - crop_w)

    if framing_mode == "left":
        crop_x = 0
    elif framing_mode == "right":
        crop_x = max_x
    elif framing_mode == "center":
        crop_x = max_x // 2
    else:
        norm_x = max(0.0, min(1.0, float(auto_crop_x)))
        crop_x = max(0, min(max_x, round(norm_x * source_width - crop_w / 2.0)))

    return f"[0:v]crop={crop_w}:{crop_h}:{crop_x}:0,scale=1080:1920{ass_suffix}[vout]"
