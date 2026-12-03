import { useEffect, useMemo, useRef, useState } from "react";
import type { RenderClipBody } from "../api";
import {
  FRAMING_LABELS,
  FRAMING_OPTIONS,
  commitDraftTrim,
  formatTimestamp,
  getRawDuration,
  isTrimDurationValid,
  resolveVideoDims,
  roundAndClampTrimRange,
} from "../format";
import {
  computeObjectPositionPercent,
  getActiveSubtitleState,
  groupWordsIntoChunks,
  type ClipItem,
  type FramingMode,
  type WordToken,
} from "../types";

export interface ClipStudioProps {
  jobId: string;
  clip: ClipItem;
  queuePending: number;
  onPrepareClip: (clipId: string) => void;
  onRenderClip: (clipId: string, body: RenderClipBody) => Promise<void>;
}

function getFramingObjectPositionPct(
  mode: FramingMode,
  autoCropX: number,
  width: number,
  height: number,
): number {
  if (mode === "left") {
    return 0;
  }
  if (mode === "center") {
    return 50;
  }
  if (mode === "right") {
    return 100;
  }
  return computeObjectPositionPercent(autoCropX, width, height);
}

function seekVideo(el: HTMLVideoElement | null, timeSec: number): void {
  if (!el || !Number.isFinite(timeSec)) {
    return;
  }
  try {
    el.currentTime = Math.max(0, timeSec);
  } catch {
    // Ignore seek errors before media metadata is ready.
  }
}

export function ClipStudio({
  jobId,
  clip,
  queuePending,
  onPrepareClip,
  onRenderClip,
}: ClipStudioProps) {
  const fgVideoRef = useRef<HTMLVideoElement | null>(null);
  const bgVideoRef = useRef<HTMLVideoElement | null>(null);
  const initializedKeyRef = useRef<string>("");

  const [framingMode, setFramingMode] = useState<FramingMode>(
    clip.framing_mode ?? clip.suggested_mode ?? "center",
  );
  const [loadedDuration, setLoadedDuration] = useState<number | null>(null);
  const [loadedDims, setLoadedDims] = useState<{ w: number; h: number } | null>(null);
  const [trimStart, setTrimStart] = useState<number>(clip.trim_start_sec ?? 0);
  const [trimEnd, setTrimEnd] = useState<number>(
    clip.trim_end_sec ?? getRawDuration(clip, null),
  );
  const [startDraft, setStartDraft] = useState<string>(() =>
    (clip.trim_start_sec ?? 0).toFixed(1),
  );
  const [endDraft, setEndDraft] = useState<string>(() =>
    (clip.trim_end_sec ?? getRawDuration(clip, null)).toFixed(1),
  );
  const [editableWords, setEditableWords] = useState<WordToken[]>(() =>
    clip.words.map((w) => ({ ...w })),
  );
  const [currentTime, setCurrentTime] = useState<number>(clip.trim_start_sec ?? 0);
  const [isPlaying, setIsPlaying] = useState<boolean>(false);
  const [isMuted, setIsMuted] = useState<boolean>(false);
  const [mediaError, setMediaError] = useState<string | null>(null);
  const [isSubmittingRender, setIsSubmittingRender] = useState<boolean>(false);
  const [renderSubmitError, setRenderSubmitError] = useState<string | null>(null);

  const rawDuration = getRawDuration(clip, loadedDuration);
  const videoDims = resolveVideoDims(clip, loadedDims);
  const objectPosPct = getFramingObjectPositionPct(
    framingMode,
    clip.auto_crop_x,
    videoDims.w,
    videoDims.h,
  );

  // Initialize studio draft once per clip or when prepare transitions into ready.
  useEffect(() => {
    const readyKey =
      clip.prepare_status === "ready"
        ? `${jobId}:${clip.clip_id}:ready:${clip.raw_video_url ?? ""}`
        : `${jobId}:${clip.clip_id}:pending`;

    if (initializedKeyRef.current === readyKey) {
      return;
    }
    initializedKeyRef.current = readyKey;

    setLoadedDuration(null);
    setLoadedDims(null);
    setIsPlaying(false);
    setMediaError(null);
    setRenderSubmitError(null);

    const initialDur = getRawDuration(clip, null);
    const rawStart = clip.trim_start_sec ?? 0;
    const rawEnd = clip.trim_end_sec ?? initialDur;
    const [clampedStart, clampedEnd] = roundAndClampTrimRange(
      rawStart,
      rawEnd,
      initialDur,
      0,
      initialDur,
    );

    setFramingMode(clip.framing_mode ?? clip.suggested_mode ?? "center");
    setTrimStart(clampedStart);
    setTrimEnd(clampedEnd);
    setStartDraft(clampedStart.toFixed(1));
    setEndDraft(clampedEnd.toFixed(1));
    setCurrentTime(clampedStart);
    setEditableWords(clip.words.map((w) => ({ ...w })));
  }, [jobId, clip]);

  // Keep background blur_fit video aligned when toggling modes or changing media.
  useEffect(() => {
    const fg = fgVideoRef.current;
    const bg = bgVideoRef.current;
    if (framingMode !== "blur_fit" || !fg || !bg) {
      return;
    }
    seekVideo(bg, fg.currentTime);
    if (!fg.paused) {
      void bg.play().catch(() => {});
    } else {
      bg.pause();
    }
  }, [framingMode, clip.raw_video_url]);

  // Smooth rAF loop for subtitle sync + [trimStart, trimEnd] clamping and looping.
  useEffect(() => {
    if (!isPlaying || clip.prepare_status !== "ready") {
      return;
    }
    let frameId = 0;

    const tick = () => {
      const fg = fgVideoRef.current;
      if (!fg) {
        return;
      }
      let now = fg.currentTime;
      if (now < trimStart - 0.05 || now >= trimEnd) {
        seekVideo(fg, trimStart);
        if (framingMode === "blur_fit") {
          seekVideo(bgVideoRef.current, trimStart);
        }
        now = trimStart;
      } else if (framingMode === "blur_fit" && bgVideoRef.current) {
        if (Math.abs(bgVideoRef.current.currentTime - now) > 0.08) {
          seekVideo(bgVideoRef.current, now);
        }
      }

      setCurrentTime(Math.max(trimStart, Math.min(trimEnd, now)));
      if (!fg.paused) {
        frameId = window.requestAnimationFrame(tick);
      }
    };

    frameId = window.requestAnimationFrame(tick);
    return () => window.cancelAnimationFrame(frameId);
  }, [isPlaying, trimStart, trimEnd, framingMode, clip.prepare_status]);

  const chunks = useMemo(
    () => groupWordsIntoChunks(editableWords, trimStart, trimEnd, 3),
    [editableWords, trimStart, trimEnd],
  );
  const activeSub = useMemo(
    () => getActiveSubtitleState(chunks, currentTime),
    [chunks, currentTime],
  );

  const applyTrimChange = (nextStart: number, nextEnd: number, jumpTo: "start" | "end") => {
    const [finalS, finalE] = roundAndClampTrimRange(
      nextStart,
      nextEnd,
      rawDuration,
      trimStart,
      trimEnd,
    );
    setTrimStart(finalS);
    setTrimEnd(finalE);
    setStartDraft(finalS.toFixed(1));
    setEndDraft(finalE.toFixed(1));

    const fg = fgVideoRef.current;
    const targetTime = jumpTo === "start" ? finalS : Math.min(currentTime, finalE);
    const clampedCurrent = Math.max(finalS, Math.min(finalE, targetTime));
    setCurrentTime(clampedCurrent);
    if (fg && (fg.currentTime < finalS || fg.currentTime > finalE || jumpTo === "start")) {
      seekVideo(fg, clampedCurrent);
      if (framingMode === "blur_fit") {
        seekVideo(bgVideoRef.current, clampedCurrent);
      }
    }
  };

  const commitNumericDraft = (which: "start" | "end") => {
    const [nextS, nextE] = commitDraftTrim(
      which === "start" ? startDraft : endDraft,
      which,
      trimStart,
      trimEnd,
      rawDuration,
    );
    applyTrimChange(nextS, nextE, which);
  };

  const handleLoadedMetadata = () => {
    const fg = fgVideoRef.current;
    if (!fg) {
      return;
    }
    setMediaError(null);
    if (fg.videoWidth > 0 && fg.videoHeight > 0) {
      setLoadedDims({ w: fg.videoWidth, h: fg.videoHeight });
    }
    if (Number.isFinite(fg.duration) && fg.duration > 0) {
      const hadNoBufferDur = getRawDuration(clip, null) <= 0;
      setLoadedDuration(fg.duration);
      const boundedDur = getRawDuration(clip, fg.duration);
      const baseStart = hadNoBufferDur ? (clip.trim_start_sec ?? 0) : trimStart;
      const baseEnd = hadNoBufferDur ? (clip.trim_end_sec ?? boundedDur) : trimEnd;
      const [clampedS, clampedE] = roundAndClampTrimRange(
        baseStart,
        baseEnd,
        boundedDur,
        trimStart,
        trimEnd,
      );
      setTrimStart(clampedS);
      setTrimEnd(clampedE);
      setStartDraft(clampedS.toFixed(1));
      setEndDraft(clampedE.toFixed(1));
      if (fg.currentTime < clampedS || fg.currentTime > clampedE) {
        seekVideo(fg, clampedS);
        if (framingMode === "blur_fit") {
          seekVideo(bgVideoRef.current, clampedS);
        }
        setCurrentTime(clampedS);
      }
    }
  };

  const handleBgLoadedMetadata = () => {
    const bg = bgVideoRef.current;
    const fg = fgVideoRef.current;
    if (!bg) {
      return;
    }
    seekVideo(bg, fg?.currentTime ?? trimStart);
    if (fg && !fg.paused) {
      void bg.play().catch(() => {});
    }
  };

  const handlePlay = () => {
    const fg = fgVideoRef.current;
    if (fg && (fg.currentTime < trimStart || fg.currentTime >= trimEnd)) {
      seekVideo(fg, trimStart);
      setCurrentTime(trimStart);
    }
    if (framingMode === "blur_fit" && bgVideoRef.current && fg) {
      seekVideo(bgVideoRef.current, fg.currentTime);
      void bgVideoRef.current.play().catch(() => {});
    }
    setIsPlaying(true);
  };

  const handlePause = () => {
    if (bgVideoRef.current) {
      bgVideoRef.current.pause();
    }
    setIsPlaying(false);
  };

  const handleEnded = () => {
    const fg = fgVideoRef.current;
    if (!fg) {
      return;
    }
    seekVideo(fg, trimStart);
    if (framingMode === "blur_fit" && bgVideoRef.current) {
      seekVideo(bgVideoRef.current, trimStart);
      void bgVideoRef.current.play().catch(() => {});
    }
    setCurrentTime(trimStart);
    void fg.play().catch(() => {
      setIsPlaying(false);
    });
  };

  const handleSeeked = () => {
    const fg = fgVideoRef.current;
    if (!fg) {
      return;
    }
    const clamped = Math.max(trimStart, Math.min(trimEnd, fg.currentTime));
    if (framingMode === "blur_fit" && bgVideoRef.current) {
      seekVideo(bgVideoRef.current, clamped);
    }
    setCurrentTime(clamped);
  };

  const togglePlayPause = () => {
    const fg = fgVideoRef.current;
    if (!fg) {
      return;
    }
    if (fg.paused || fg.ended) {
      if (fg.currentTime < trimStart || fg.currentTime >= trimEnd) {
        seekVideo(fg, trimStart);
      }
      void fg.play().catch(() => {});
    } else {
      fg.pause();
    }
  };

  const jumpToTime = (sec: number) => {
    const clamped = Math.max(trimStart, Math.min(trimEnd, sec));
    seekVideo(fgVideoRef.current, clamped);
    if (framingMode === "blur_fit") {
      seekVideo(bgVideoRef.current, clamped);
    }
    setCurrentTime(clamped);
  };

  const handleWordChange = (index: number, nextText: string) => {
    setEditableWords((prev) =>
      prev.map((item, idx) => (idx === index ? { ...item, text: nextText } : item)),
    );
  };

  const handleRenderSubmit = async () => {
    const [s1, e1] = commitDraftTrim(startDraft, "start", trimStart, trimEnd, rawDuration);
    const [effectiveStart, effectiveEnd] = commitDraftTrim(
      endDraft,
      "end",
      s1,
      e1,
      rawDuration,
    );
    if (effectiveStart !== trimStart || effectiveEnd !== trimEnd) {
      applyTrimChange(effectiveStart, effectiveEnd, "start");
    }
    if (!isTrimDurationValid(effectiveStart, effectiveEnd)) {
      setRenderSubmitError("Durasi klip minimal 5.0 detik untuk dirender.");
      return;
    }
    setRenderSubmitError(null);
    setIsSubmittingRender(true);
    try {
      const cleanedWords = editableWords
        .map((w) => ({ ...w, text: w.text.trim() }))
        .filter((w) => w.text.length > 0);
      await onRenderClip(clip.clip_id, {
        framing_mode: framingMode,
        trim_start_sec: effectiveStart,
        trim_end_sec: effectiveEnd,
        words: cleanedWords,
      });
    } catch (err) {
      setRenderSubmitError(
        err instanceof Error ? err.message : "Gagal memulai render MP4.",
      );
    } finally {
      setIsSubmittingRender(false);
    }
  };

  if (clip.prepare_status === "queued" || clip.prepare_status === "preparing") {
    return (
      <section className="clip-studio-state" aria-label="Studio Preview Klip">
        <div className="studio-state-card" role="status">
          <span className="status-pill status-pill-preparing">
            {clip.prepare_status === "queued"
              ? "Antrean: menunggu giliran..."
              : "Menyiapkan klip..."}
          </span>
          <h2>{clip.title}</h2>
          <p>
            Mengunduh segmen video, membuat timestamp per kata dengan faster-whisper, dan mendeteksi posisi wajah pembicara.
          </p>
        </div>
      </section>
    );
  }

  if (clip.prepare_status === "failed") {
    return (
      <section className="clip-studio-state" aria-label="Studio Preview Klip">
        <div className="studio-state-card studio-state-error" role="alert">
          <h2>Persiapan Klip Gagal: {clip.title}</h2>
          <p>{clip.error || "Gagal menyiapkan media klip."}</p>
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => onPrepareClip(clip.clip_id)}
          >
            Coba Siapkan Ulang
          </button>
        </div>
      </section>
    );
  }

  if (clip.prepare_status !== "ready" || !clip.raw_video_url) {
    return (
      <section className="clip-studio-state" aria-label="Studio Preview Klip">
        <div className="studio-state-card">
          <h2>{clip.title}</h2>
          <p>Klip ini belum diunduh. Klik tombol di bawah untuk menyiapkan preview 9:16.</p>
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => onPrepareClip(clip.clip_id)}
          >
            Siapkan Klip
          </button>
        </div>
      </section>
    );
  }

  const trimDuration = Math.round(Math.max(0, trimEnd - trimStart) * 10) / 10;
  const trimValid = isTrimDurationValid(trimStart, trimEnd);
  const bufferOffset = clip.buffer_start_sec ?? 0;
  const startSliderPct = rawDuration > 0 ? (trimStart / rawDuration) * 100 : 0;
  const endSliderPct = rawDuration > 0 ? (trimEnd / rawDuration) * 100 : 100;
  const isRenderBusy =
    clip.render_status === "queued" || clip.render_status === "rendering";

  return (
    <section className="clip-studio" aria-label="Studio Edit Klip 9:16">
      <div className="studio-header-bar">
        <div>
          <h2 className="studio-title">{clip.title}</h2>
          <p className="studio-meta">
            Resolusi sumber: {videoDims.w}x{videoDims.h} | Saran framing:{" "}
            {FRAMING_LABELS[clip.suggested_mode]}
          </p>
        </div>
      </div>

      <div className="clip-studio-grid">
        <div className="studio-player-col">
          <div className="preview-viewport">
            {framingMode === "blur_fit" && (
              <video
                key="bg"
                ref={bgVideoRef}
                className="preview-video preview-video-blur-bg"
                src={clip.raw_video_url}
                muted
                playsInline
                preload="metadata"
                onLoadedMetadata={handleBgLoadedMetadata}
                aria-hidden="true"
                tabIndex={-1}
              />
            )}

            <video
              key="fg"
              ref={fgVideoRef}
              className={
                framingMode === "blur_fit"
                  ? "preview-video preview-video-fit-fg"
                  : "preview-video preview-video-cover"
              }
              style={
                framingMode === "blur_fit"
                  ? undefined
                  : { objectPosition: `${objectPosPct}% center` }
              }
              src={clip.raw_video_url}
              playsInline
              preload="metadata"
              muted={isMuted}
              onLoadedMetadata={handleLoadedMetadata}
              onPlay={handlePlay}
              onPause={handlePause}
              onEnded={handleEnded}
              onSeeked={handleSeeked}
              onError={() =>
                setMediaError("Video raw.mp4 gagal dimuat. Coba siapkan ulang klip.")
              }
              onClick={togglePlayPause}
            />

            {activeSub && (
              <div className="subtitle-overlay" aria-live="off">
                <p className="subtitle-line">
                  {activeSub.chunk.map((word, idx) => (
                    <span
                      key={`${word.start}-${idx}`}
                      className={
                        idx === activeSub.activeIndex
                          ? "subtitle-word subtitle-word-active"
                          : "subtitle-word"
                      }
                    >
                      {word.text}
                      {idx < activeSub.chunk.length - 1 ? " " : ""}
                    </span>
                  ))}
                </p>
              </div>
            )}
          </div>

          <div className="player-controls">
            <button
              type="button"
              className="btn btn-secondary player-btn"
              onClick={togglePlayPause}
              aria-label={isPlaying ? "Jeda video" : "Putar video"}
            >
              {isPlaying ? "Jeda" : "Putar"}
            </button>

            <input
              type="range"
              className="player-scrubber"
              aria-label="Posisi putar klip"
              min={trimStart}
              max={Math.max(trimStart + 0.1, trimEnd)}
              step={0.05}
              value={Math.max(trimStart, Math.min(trimEnd, currentTime))}
              onChange={(e) => jumpToTime(Number(e.target.value))}
            />

            <span className="player-time">
              {formatTimestamp(Math.max(0, currentTime - trimStart))} /{" "}
              {formatTimestamp(trimDuration)}
            </span>

            <button
              type="button"
              className="btn btn-secondary player-btn"
              onClick={() => setIsMuted((m) => !m)}
              aria-pressed={isMuted}
            >
              {isMuted ? "Suara Mati" : "Bisu"}
            </button>
          </div>

          {mediaError && (
            <div className="banner banner-danger" role="alert">
              <span>{mediaError}</span>
              <button
                type="button"
                className="btn btn-secondary"
                onClick={() => onPrepareClip(clip.clip_id)}
              >
                Siapkan Ulang
              </button>
            </div>
          )}
        </div>

        <div className="studio-controls-col">
          <div className="control-card">
            <div className="control-card-head">
              <h3 className="control-heading">Framing 9:16</h3>
              {framingMode === "auto" && (
                <span className="control-note">
                  Posisi X: {Math.round(objectPosPct)}%
                </span>
              )}
            </div>
            <div className="framing-group" role="group" aria-label="Pilih mode framing">
              {FRAMING_OPTIONS.map((opt) => {
                const isSelected = framingMode === opt.mode;
                const isSuggested = clip.suggested_mode === opt.mode;
                return (
                  <button
                    key={opt.mode}
                    type="button"
                    className={
                      isSelected ? "btn framing-btn framing-btn-active" : "btn framing-btn"
                    }
                    onClick={() => setFramingMode(opt.mode)}
                    aria-pressed={isSelected}
                  >
                    <span>{opt.label}</span>
                    {isSuggested && <span className="framing-suggested">Saran</span>}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="control-card">
            <div className="control-card-head">
              <h3 className="control-heading">Trim Klip</h3>
              <span className="control-note">
                Durasi: {trimDuration.toFixed(1)} dtk (min 5.0 dtk)
              </span>
            </div>

            <div className="dual-range-wrap">
              <div className="dual-range-track">
                <div
                  className="dual-range-fill"
                  style={{
                    left: `${startSliderPct}%`,
                    width: `${Math.max(0, endSliderPct - startSliderPct)}%`,
                  }}
                />
              </div>
              <input
                type="range"
                className="dual-range-input"
                aria-label="Geser awal trim"
                min={0}
                max={Math.max(0, rawDuration)}
                step={0.1}
                value={trimStart}
                style={{ zIndex: trimStart > rawDuration * 0.5 ? 3 : 1 }}
                onChange={(e) =>
                  applyTrimChange(Number(e.target.value), trimEnd, "start")
                }
              />
              <input
                type="range"
                className="dual-range-input"
                aria-label="Geser akhir trim"
                min={0}
                max={Math.max(0, rawDuration)}
                step={0.1}
                value={trimEnd}
                style={{ zIndex: 2 }}
                onChange={(e) =>
                  applyTrimChange(trimStart, Number(e.target.value), "end")
                }
              />
            </div>

            <div className="trim-inputs-row">
              <label className="trim-number-field">
                <span>Mulai (dtk)</span>
                <input
                  type="number"
                  min={0}
                  max={Math.max(0, rawDuration)}
                  step={0.1}
                  value={startDraft}
                  onChange={(e) => setStartDraft(e.target.value)}
                  onBlur={() => commitNumericDraft("start")}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      commitNumericDraft("start");
                    }
                  }}
                />
              </label>

              <label className="trim-number-field">
                <span>Selesai (dtk)</span>
                <input
                  type="number"
                  min={0}
                  max={Math.max(0, rawDuration)}
                  step={0.1}
                  value={endDraft}
                  onChange={(e) => setEndDraft(e.target.value)}
                  onBlur={() => commitNumericDraft("end")}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") {
                      e.preventDefault();
                      commitNumericDraft("end");
                    }
                  }}
                />
              </label>
            </div>

            <p className="trim-video-window">
              Posisi di video asli: {formatTimestamp(bufferOffset + trimStart)} -{" "}
              {formatTimestamp(bufferOffset + trimEnd)} (dari 0 - {rawDuration.toFixed(1)} dtk segmen)
            </p>
          </div>

          <div className="control-card">
            <div className="control-card-head">
              <h3 className="control-heading">
                Edit Subtitle Kata ({editableWords.length})
              </h3>
              {clip.words.length > 0 && (
                <button
                  type="button"
                  className="btn-link"
                  onClick={() =>
                    setEditableWords(clip.words.map((w) => ({ ...w })))
                  }
                >
                  Reset Teks
                </button>
              )}
            </div>

            {editableWords.length === 0 ? (
              <p className="empty-words-note">
                Tidak ada transkrip kata terdeteksi untuk klip ini.
              </p>
            ) : (
              <div className="word-editor-list">
                {editableWords.map((word, index) => {
                  const inTrim = word.end > trimStart && word.start < trimEnd;
                  return (
                    <div
                      key={`${word.start}-${word.end}-${index}`}
                      className={inTrim ? "word-row" : "word-row word-row-outside"}
                    >
                      <button
                        type="button"
                        className="word-time-btn"
                        onClick={() => jumpToTime(word.start)}
                        title="Lompat ke detik kata ini"
                      >
                        {word.start.toFixed(1)}s
                      </button>
                      <input
                        type="text"
                        className="word-text-input"
                        aria-label={`Kata ke-${index + 1} pada detik ${word.start.toFixed(1)}`}
                        value={word.text}
                        onChange={(e) => handleWordChange(index, e.target.value)}
                      />
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          <div className="control-card render-card">
            <div className="control-card-head">
              <h3 className="control-heading">Render & Ekspor MP4</h3>
              <span className="control-note">1080x1920 H.264/AAC</span>
            </div>

            {!trimValid && (
              <p className="banner banner-warn" role="alert">
                Durasi trim minimal 5.0 detik agar bisa dirender.
              </p>
            )}

            {renderSubmitError && (
              <p className="banner banner-danger" role="alert">
                {renderSubmitError}
              </p>
            )}

            {clip.render_status === "failed" && (
              <p className="banner banner-danger" role="alert">
                Render gagal: {clip.error || "Terjadi kesalahan saat render FFmpeg."}
              </p>
            )}

            {(clip.render_status === "queued" || clip.render_status === "rendering") && (
              <div className="banner banner-info" role="status">
                {clip.render_status === "queued"
                  ? `Antrean: menunggu giliran render...${queuePending > 0 ? ` (${queuePending} tugas)` : ""}`
                  : "Sedang merender video 9:16 dan membakar subtitle..."}
              </div>
            )}

            <div className="render-actions">
              <button
                type="button"
                className="btn btn-primary"
                onClick={handleRenderSubmit}
                disabled={isRenderBusy || isSubmittingRender || !trimValid}
              >
                {isSubmittingRender || isRenderBusy ? "Merender..." : "Render MP4"}
              </button>

              {clip.render_status === "ready" && clip.final_video_url && (
                <a
                  className="btn btn-download"
                  href={clip.final_video_url}
                  download={`${clip.clip_id}.mp4`}
                >
                  Download MP4
                </a>
              )}
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
