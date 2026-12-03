import { clampTrimRange, type ClipItem, type FramingMode, type JobState } from "./types";

export const FRAMING_OPTIONS: ReadonlyArray<{ mode: FramingMode; label: string }> = [
  { mode: "auto", label: "Auto" },
  { mode: "left", label: "Kiri" },
  { mode: "center", label: "Tengah" },
  { mode: "right", label: "Kanan" },
  { mode: "blur_fit", label: "Fit + Blur" },
];

export const FRAMING_LABELS: Record<FramingMode, string> = {
  auto: "Auto",
  left: "Kiri",
  center: "Tengah",
  right: "Kanan",
  blur_fit: "Fit + Blur",
};

/** Format seconds into MM:SS or H:MM:SS for timestamps and durations. */
export function formatTimestamp(totalSeconds: number): string {
  if (!Number.isFinite(totalSeconds) || totalSeconds < 0) {
    return "00:00";
  }
  const whole = Math.floor(totalSeconds);
  const hrs = Math.floor(whole / 3600);
  const mins = Math.floor((whole % 3600) / 60);
  const secs = whole % 60;
  const mm = String(mins).padStart(2, "0");
  const ss = String(secs).padStart(2, "0");
  return hrs > 0 ? `${hrs}:${mm}:${ss}` : `${mm}:${ss}`;
}

/** Format remaining ETA seconds into a readable Indonesian estimate string. */
export function formatEta(etaSec: number | null): string | null {
  if (etaSec === null || !Number.isFinite(etaSec) || etaSec < 0) {
    return null;
  }
  const whole = Math.ceil(etaSec);
  if (whole < 60) {
    return `~${whole} dtk`;
  }
  if (whole < 3600) {
    const mins = Math.floor(whole / 60);
    const secs = whole % 60;
    return secs > 0 ? `~${mins} mnt ${secs} dtk` : `~${mins} mnt`;
  }
  const hrs = Math.floor(whole / 3600);
  const mins = Math.floor((whole % 3600) / 60);
  return mins > 0 ? `~${hrs} jam ${mins} mnt` : `~${hrs} jam`;
}

/** Resolve safe raw.mp4 duration bounded by backend buffer window when known. */
export function getRawDuration(clip: ClipItem, loadedDuration: number | null): number {
  const bufferDur =
    clip.buffer_start_sec !== null && clip.buffer_end_sec !== null
      ? Math.max(0, clip.buffer_end_sec - clip.buffer_start_sec)
      : null;
  const videoDur =
    loadedDuration !== null && Number.isFinite(loadedDuration) && loadedDuration > 0
      ? loadedDuration
      : null;

  if (bufferDur !== null && videoDur !== null) {
    return Math.min(bufferDur, videoDur);
  }
  return bufferDur ?? videoDur ?? 0;
}

/** Resolve source video dimensions, preferring loaded video metadata over backend fallback. */
export function resolveVideoDims(
  clip: ClipItem,
  loadedDims: { w: number; h: number } | null,
): { w: number; h: number } {
  if (loadedDims && loadedDims.w > 0 && loadedDims.h > 0) {
    return loadedDims;
  }
  return {
    w: clip.source_width > 0 ? clip.source_width : 1920,
    h: clip.source_height > 0 ? clip.source_height : 1080,
  };
}

/** True while a job or any of its clips is queued or actively running in the worker. */
export function isJobBusy(job: JobState | null): boolean {
  if (!job) {
    return false;
  }
  if (job.status === "queued" || job.status === "analyzing") {
    return true;
  }
  return job.clips.some(
    (clip) =>
      clip.prepare_status === "queued" ||
      clip.prepare_status === "preparing" ||
      clip.render_status === "queued" ||
      clip.render_status === "rendering",
  );
}

/** Check minimum 5.0s clip duration in integer tenths to avoid IEEE-754 precision drift. */
export function isTrimDurationValid(start: number, end: number): boolean {
  if (!Number.isFinite(start) || !Number.isFinite(end)) {
    return false;
  }
  return Math.round((end - start) * 10) >= 50;
}

/** Clamp trim bounds in integer tenths inside [0, rawDuration] while enforcing >= 5.0s when possible. */
export function roundAndClampTrimRange(
  nextStart: number,
  nextEnd: number,
  rawDuration: number,
  fallbackStart = 0,
  fallbackEnd = rawDuration,
): [number, number] {
  const safeDuration = Number.isFinite(rawDuration) && rawDuration > 0 ? rawDuration : 0;
  const safeStart = Number.isFinite(nextStart)
    ? nextStart
    : Number.isFinite(fallbackStart)
      ? fallbackStart
      : 0;
  const safeEnd = Number.isFinite(nextEnd)
    ? nextEnd
    : Number.isFinite(fallbackEnd)
      ? fallbackEnd
      : safeDuration;

  const [clampedS, clampedE] = clampTrimRange(safeStart, safeEnd, safeDuration, 5);
  const maxTenths = Math.floor(safeDuration * 10 + 1e-9);
  if (maxTenths <= 50) {
    return [
      Math.max(0, Math.min(safeDuration, Math.round(clampedS * 10) / 10)),
      Math.max(0, Math.min(safeDuration, Math.floor(clampedE * 10 + 1e-9) / 10)),
    ];
  }

  let startTenths = Math.max(0, Math.min(Math.round(clampedS * 10), maxTenths - 50));
  let endTenths = Math.min(maxTenths, Math.max(Math.round(clampedE * 10), startTenths + 50));
  if (endTenths - startTenths < 50) {
    startTenths = Math.max(0, endTenths - 50);
  }
  return [startTenths / 10, endTenths / 10];
}

/** Parse and commit a numeric trim input draft string, reverting on empty/invalid input. */
export function commitDraftTrim(
  draft: string,
  which: "start" | "end",
  currentStart: number,
  currentEnd: number,
  rawDuration: number,
): [number, number] {
  const trimmed = draft.trim();
  if (!trimmed) {
    return [currentStart, currentEnd];
  }
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed)) {
    return [currentStart, currentEnd];
  }
  return which === "start"
    ? roundAndClampTrimRange(parsed, currentEnd, rawDuration, currentStart, currentEnd)
    : roundAndClampTrimRange(currentStart, parsed, rawDuration, currentStart, currentEnd);
}
