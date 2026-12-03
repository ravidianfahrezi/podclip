export type FramingMode = "auto" | "left" | "center" | "right" | "blur_fit";
export type JobStatus = "queued" | "analyzing" | "ready" | "failed";
export type PrepareStatus = "idle" | "queued" | "preparing" | "ready" | "failed";
export type RenderStatus = "idle" | "queued" | "rendering" | "ready" | "failed";

export interface WordToken {
  text: string;
  start: number;
  end: number;
}

export interface VideoMeta {
  title: string;
  duration_sec: number;
  thumbnail_url: string | null;
}

export interface ClipItem {
  clip_id: string;
  title: string;
  summary: string;
  reason: string;
  start_sec: number;
  end_sec: number;
  source_width: number;
  source_height: number;
  buffer_start_sec: number | null;
  buffer_end_sec: number | null;
  trim_start_sec: number | null;
  trim_end_sec: number | null;
  prepare_status: PrepareStatus;
  render_status: RenderStatus;
  suggested_mode: FramingMode;
  auto_crop_x: number;
  framing_mode: FramingMode | null;
  error: string | null;
  words: WordToken[];
  raw_video_url: string | null;
  final_video_url: string | null;
}

export interface JobState {
  job_id: string;
  youtube_url: string;
  status: JobStatus;
  queue_pending: number;
  progress_pct: number;
  eta_sec: number | null;
  stage_message: string;
  error: string | null;
  video_meta: VideoMeta | null;
  video_summary: string;
  clips: ClipItem[];
  created_at: string;
}

export interface HealthResponse {
  ok: boolean;
  ffmpeg: boolean;
  yt_dlp: boolean;
  gemini_configured: boolean;
  whisper_clip_model: string;
  whisper_fallback_model: string;
}

const PAUSE_BREAK_SEC = 0.6;
const SENTENCE_ENDINGS = [".", "!", "?"];

/** Group words inside [trimStart, trimEnd] into CapCut chunks matching backend rules. */
export function groupWordsIntoChunks(
  words: WordToken[],
  trimStart: number,
  trimEnd: number,
  maxWords = 3,
): WordToken[][] {
  if (trimEnd <= trimStart || words.length === 0) {
    return [];
  }

  const limit = Math.max(1, maxWords);
  const filtered: WordToken[] = [];
  for (const word of words) {
    const trimmed = word.text.trim();
    if (trimmed.length === 0) {
      continue;
    }
    const start = Math.max(trimStart, word.start);
    const end = Math.min(trimEnd, word.end);
    if (end > start) {
      filtered.push({ text: trimmed, start, end });
    }
  }

  const chunks: WordToken[][] = [];
  let current: WordToken[] = [];

  for (const word of filtered) {
    if (current.length > 0) {
      const prev = current[current.length - 1];
      const pause = word.start - prev.end;
      const prevTrimmed = prev.text.trim();
      const endsSentence = SENTENCE_ENDINGS.some((mark) => prevTrimmed.endsWith(mark));
      if (current.length >= limit || pause > PAUSE_BREAK_SEC || endsSentence) {
        chunks.push(current);
        current = [];
      }
    }
    current.push(word);
  }

  if (current.length > 0) {
    chunks.push(current);
  }

  return chunks;
}

/** Return the subtitle chunk and highlighted word index active at currentTime. */
export function getActiveSubtitleState(
  chunks: WordToken[][],
  currentTime: number,
): { chunk: WordToken[]; activeIndex: number } | null {
  for (const chunk of chunks) {
    if (chunk.length === 0) {
      continue;
    }
    const chunkStart = chunk[0].start;
    const chunkEnd = chunk[chunk.length - 1].end;
    if (currentTime < chunkStart || currentTime > chunkEnd) {
      continue;
    }

    let activeIndex = 0;
    for (let i = 0; i < chunk.length; i += 1) {
      if (currentTime >= chunk[i].start) {
        activeIndex = i;
      }
    }
    return { chunk, activeIndex };
  }
  return null;
}

/** Clamp [start, end] inside [0, rawDuration] while enforcing minLen when duration allows. */
export function clampTrimRange(
  start: number,
  end: number,
  rawDuration: number,
  minLen = 5,
): [number, number] {
  const safeDuration = Math.max(0, rawDuration);
  if (safeDuration <= minLen) {
    return [0, safeDuration];
  }
  let clampedStart = Math.max(0, Math.min(start, safeDuration - minLen));
  const clampedEnd = Math.min(safeDuration, Math.max(end, clampedStart + minLen));
  if (clampedEnd - clampedStart < minLen) {
    clampedStart = Math.max(0, clampedEnd - minLen);
  }
  return [clampedStart, clampedEnd];
}

/** Map normalized crop center x in [0, 1] to CSS object-position X percentage [0, 100]. */
export function computeObjectPositionPercent(
  autoCropX: number,
  sourceWidth: number,
  sourceHeight: number,
): number {
  if (sourceWidth <= 0 || sourceHeight <= 0) {
    return 50;
  }
  const c = Math.min(1, (sourceHeight * 9) / 16 / sourceWidth);
  if (c >= 0.999) {
    return 50;
  }
  const pct = ((autoCropX - c / 2) / (1 - c)) * 100;
  return Math.max(0, Math.min(100, pct));
}
