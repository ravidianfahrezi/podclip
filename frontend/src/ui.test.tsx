import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { ApiError, getJob } from "./api";
import { ClipList } from "./components/ClipList";
import { ClipStudio } from "./components/ClipStudio";
import { getQueueBadgeText, JobHeader } from "./components/JobHeader";
import {
  commitDraftTrim,
  formatEta,
  formatTimestamp,
  getRawDuration,
  isJobBusy,
  isTrimDurationValid,
  resolveVideoDims,
  roundAndClampTrimRange,
} from "./format";
import {
  computeObjectPositionPercent,
  type ClipItem,
  type HealthResponse,
  type JobState,
} from "./types";

const baseClip: ClipItem = {
  clip_id: "clip-1",
  title: "Momen Lucu Podcast",
  summary: "Pembahasan soal kebiasaan tidur larut.",
  reason: "Hook pembuka kuat dan ada punchline jelas.",
  start_sec: 120,
  end_sec: 165,
  source_width: 1920,
  source_height: 1080,
  buffer_start_sec: 112,
  buffer_end_sec: 173,
  trim_start_sec: 8,
  trim_end_sec: 53,
  prepare_status: "ready",
  render_status: "idle",
  suggested_mode: "auto",
  auto_crop_x: 0.25,
  framing_mode: null,
  error: null,
  words: [
    { text: "Halo", start: 8.0, end: 8.4 },
    { text: "semua", start: 8.5, end: 8.9 },
  ],
  raw_video_url: "/api/jobs/job123/clips/clip-1/raw.mp4",
  final_video_url: null,
};

const baseJob: JobState = {
  job_id: "job123",
  youtube_url: "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
  status: "ready",
  queue_pending: 0,
  progress_pct: 100,
  eta_sec: null,
  stage_message: "Analisis selesai.",
  error: null,
  video_meta: {
    title: "Episode 12 Podcast",
    duration_sec: 3665,
    thumbnail_url: null,
  },
  video_summary: "Ringkasan podcast tentang produktivitas.",
  clips: [baseClip],
  created_at: "2026-12-02T10:00:00Z",
};

describe("format helpers", () => {
  it("formats MM:SS and H:MM:SS timestamps accurately", () => {
    expect(formatTimestamp(0)).toBe("00:00");
    expect(formatTimestamp(125)).toBe("02:05");
    expect(formatTimestamp(3665)).toBe("1:01:05");
  });

  it("formats ETA countdown and detects busy job states", () => {
    expect(formatEta(null)).toBeNull();
    expect(formatEta(42)).toBe("~42 dtk");
    expect(formatEta(135)).toBe("~2 mnt 15 dtk");

    expect(isJobBusy(baseJob)).toBe(false);
    expect(isJobBusy({ ...baseJob, status: "queued" })).toBe(true);
    expect(
      isJobBusy({
        ...baseJob,
        clips: [{ ...baseClip, render_status: "rendering" }],
      }),
    ).toBe(true);
  });

  it("bounds raw duration to buffer window and resolves video dimensions", () => {
    expect(getRawDuration(baseClip, null)).toBe(61);
    expect(getRawDuration(baseClip, 59.5)).toBe(59.5);
    expect(getRawDuration(baseClip, 64)).toBe(61);
    expect(resolveVideoDims(baseClip, null)).toEqual({ w: 1920, h: 1080 });
    expect(resolveVideoDims(baseClip, { w: 1280, h: 720 })).toEqual({
      w: 1280,
      h: 720,
    });
  });

  it("validates 5.0s trim range in tenths without IEEE-754 false negatives", () => {
    expect(12.2 - 7.2).toBeLessThan(5);
    expect(isTrimDurationValid(7.2, 12.2)).toBe(true);
    expect(isTrimDurationValid(7.2, 12.1)).toBe(false);
    expect(roundAndClampTrimRange(7.2, 12.2, 30)).toEqual([7.2, 12.2]);
    expect(roundAndClampTrimRange(7.2, 10.0, 30)).toEqual([7.2, 12.2]);
    expect(roundAndClampTrimRange(0, 46.27, 46.27)).toEqual([0, 46.2]);
  });

  it("commits multi-digit numeric trim drafts and reverts invalid drafts", () => {
    expect(commitDraftTrim("15", "start", 8, 30, 45)).toEqual([15, 30]);
    expect(commitDraftTrim("15", "start", 8, 18, 45)).toEqual([15, 20]);
    expect(commitDraftTrim("22.4", "end", 8, 30, 45)).toEqual([8, 22.4]);
    expect(commitDraftTrim("", "start", 8, 30, 45)).toEqual([8, 30]);
    expect(commitDraftTrim("abc", "end", 8, 30, 45)).toEqual([8, 30]);
  });

  it("formats queue badge text across queued, active single, and multi-task states", () => {
    expect(getQueueBadgeText({ ...baseJob, status: "queued", queue_pending: 2 })).toBe(
      "Antrean: menunggu giliran...",
    );
    expect(getQueueBadgeText({ ...baseJob, status: "analyzing", queue_pending: 3 })).toBe(
      "Antrean: 1 berjalan, 2 menunggu",
    );
    expect(getQueueBadgeText({ ...baseJob, status: "analyzing", queue_pending: 1 })).toBe(
      "Worker aktif: 1 tugas berjalan",
    );
    expect(getQueueBadgeText({ ...baseJob, status: "ready", queue_pending: 0 })).toBeNull();
  });

  it("throws ApiError with HTTP status on non-OK API responses", async () => {
    const originalFetch = globalThis.fetch;
    globalThis.fetch = vi.fn().mockResolvedValue({
      ok: false,
      status: 404,
      json: async () => ({ detail: "Job not found: missing" }),
    } as unknown as Response);
    try {
      await expect(getJob("missing")).rejects.toSatisfy(
        (err: unknown) =>
          err instanceof ApiError &&
          err.status === 404 &&
          err.message === "Job not found: missing",
      );
    } finally {
      globalThis.fetch = originalFetch;
    }
  });
});

describe("JobHeader, ClipList, and ClipStudio SSR rendering", () => {
  it("renders health warnings, queue badge, and ETA countdown in JobHeader", () => {
    const unhealthy: HealthResponse = {
      ok: false,
      ffmpeg: false,
      yt_dlp: true,
      gemini_configured: false,
      whisper_clip_model: "small",
      whisper_fallback_model: "base",
    };

    const queuedHtml = renderToStaticMarkup(
      <JobHeader
        health={unhealthy}
        healthError={null}
        job={{
          ...baseJob,
          status: "queued",
          queue_pending: 2,
          progress_pct: 0,
          stage_message: "Menunggu antrean...",
        }}
        urlInput={baseJob.youtube_url}
        onUrlInputChange={() => {}}
        onSubmitUrl={(e) => e.preventDefault()}
        onCleanupJobs={() => {}}
        onDeleteActiveJob={() => {}}
        isSubmitting={false}
        isCleaningUp={false}
        isDeletingJob={false}
        actionError={null}
        actionNotice={null}
      />,
    );

    expect(queuedHtml).toContain("FFmpeg belum ditemukan di PATH");
    expect(queuedHtml).toContain("GEMINI_API_KEY belum diatur di backend/.env");
    expect(queuedHtml).toContain("Antrean: menunggu giliran...");
    expect(queuedHtml).toContain("Hapus Job Aktif");

    const analyzingHtml = renderToStaticMarkup(
      <JobHeader
        health={{ ...unhealthy, ok: true, ffmpeg: true, gemini_configured: true }}
        healthError={null}
        job={{
          ...baseJob,
          status: "analyzing",
          queue_pending: 1,
          progress_pct: 48,
          eta_sec: 95,
          stage_message: "Mentranskrip audio (base)...",
        }}
        urlInput={baseJob.youtube_url}
        onUrlInputChange={() => {}}
        onSubmitUrl={(e) => e.preventDefault()}
        onCleanupJobs={() => {}}
        onDeleteActiveJob={() => {}}
        isSubmitting={false}
        isCleaningUp={false}
        isDeletingJob={false}
        actionError={null}
        actionNotice={null}
      />,
    );

    expect(analyzingHtml).toContain("48%");
    expect(analyzingHtml).toContain("~1 mnt 35 dtk");
    expect(analyzingHtml).toContain("Mentranskrip audio (base)...");
    expect(analyzingHtml).toContain("faster-whisper (base)");
  });

  it("renders clip cards with timestamps, status pills, and active state", () => {
    const html = renderToStaticMarkup(
      <ClipList
        clips={[
          baseClip,
          {
            ...baseClip,
            clip_id: "clip-2",
            title: "Klip Kedua",
            prepare_status: "idle",
            render_status: "queued",
          },
        ]}
        selectedClipId="clip-1"
        onSelectClip={() => {}}
      />,
    );

    expect(html).toContain("02:00 - 02:45");
    expect(html).toContain("45 dtk");
    expect(html).toContain("Aktif");
    expect(html).toContain("Preview Klip");
    expect(html).toContain("Antrean render");
  });

  it("uses computeObjectPositionPercent in auto framing, supports blur_fit, subtitles, and Download MP4", () => {
    const expectedPct = computeObjectPositionPercent(0.25, 1920, 1080);
    expect(expectedPct).not.toBe(25);

    const autoHtml = renderToStaticMarkup(
      <ClipStudio
        jobId="job123"
        clip={baseClip}
        queuePending={0}
        onPrepareClip={() => {}}
        onRenderClip={async () => {}}
      />,
    );

    expect(autoHtml).toContain(`object-position:${expectedPct}% center`);
    expect(autoHtml).toContain("subtitle-word-active");
    expect(autoHtml).toContain("Halo");

    const blurReadyHtml = renderToStaticMarkup(
      <ClipStudio
        jobId="job123"
        clip={{
          ...baseClip,
          framing_mode: "blur_fit",
          render_status: "ready",
          final_video_url: "/api/jobs/job123/clips/clip-1/final.mp4",
        }}
        queuePending={0}
        onPrepareClip={() => {}}
        onRenderClip={async () => {}}
      />,
    );

    expect(blurReadyHtml).toContain("preview-video-blur-bg");
    expect(blurReadyHtml).toContain("preview-video-fit-fg");
    expect(blurReadyHtml).toContain("Download MP4");
    expect(blurReadyHtml).toContain('/api/jobs/job123/clips/clip-1/final.mp4');

    const boundaryHtml = renderToStaticMarkup(
      <ClipStudio
        jobId="job123"
        clip={{
          ...baseClip,
          trim_start_sec: 7.2,
          trim_end_sec: 12.2,
        }}
        queuePending={0}
        onPrepareClip={() => {}}
        onRenderClip={async () => {}}
      />,
    );

    expect(boundaryHtml).toContain("Durasi: 5.0 dtk");
    expect(boundaryHtml).not.toContain("Durasi trim minimal 5.0 detik");
    expect(boundaryHtml).not.toMatch(/<button[^>]*disabled=""[^>]*>Render MP4<\/button>/);
    expect(boundaryHtml).toMatch(/aria-label="Geser awal trim"[^>]*style="z-index:1"/);

    const lateTrimHtml = renderToStaticMarkup(
      <ClipStudio
        jobId="job123"
        clip={{
          ...baseClip,
          trim_start_sec: 45,
          trim_end_sec: 60,
          words: [
            { text: "   ", start: 45.0, end: 45.4 },
            { text: "Akhir", start: 45.5, end: 46.0 },
          ],
        }}
        queuePending={0}
        onPrepareClip={() => {}}
        onRenderClip={async () => {}}
      />,
    );

    expect(lateTrimHtml).toMatch(/aria-label="Geser awal trim"[^>]*style="z-index:3"/);
    expect(lateTrimHtml).toContain("Akhir");
    expect(lateTrimHtml).not.toContain('<span class="subtitle-word subtitle-word-active"> </span>');
  });
});
