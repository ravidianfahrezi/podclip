import { useEffect, useState, type FormEvent } from "react";
import { formatEta, formatTimestamp, isJobBusy } from "../format";
import type { HealthResponse, JobState } from "../types";

export interface JobHeaderProps {
  health: HealthResponse | null;
  healthError: string | null;
  job: JobState | null;
  urlInput: string;
  onUrlInputChange: (value: string) => void;
  onSubmitUrl: (event: FormEvent<HTMLFormElement>) => void;
  onCleanupJobs: () => void;
  onDeleteActiveJob: () => void;
  isSubmitting: boolean;
  isCleaningUp: boolean;
  isDeletingJob: boolean;
  actionError: string | null;
  actionNotice: string | null;
}

function getMissingHealthItems(health: HealthResponse): string[] {
  const missing: string[] = [];
  if (!health.ffmpeg) {
    missing.push("FFmpeg belum ditemukan di PATH");
  }
  if (!health.yt_dlp) {
    missing.push("yt-dlp belum ditemukan di PATH");
  }
  if (!health.gemini_configured) {
    missing.push("GEMINI_API_KEY belum diatur di backend/.env");
  }
  return missing;
}

export function getQueueBadgeText(job: JobState): string | null {
  if (job.status === "queued") {
    return "Antrean: menunggu giliran...";
  }
  if (job.queue_pending > 1) {
    return `Antrean: 1 berjalan, ${job.queue_pending - 1} menunggu`;
  }
  if (job.queue_pending === 1) {
    return "Worker aktif: 1 tugas berjalan";
  }
  return null;
}

export function JobHeader({
  health,
  healthError,
  job,
  urlInput,
  onUrlInputChange,
  onSubmitUrl,
  onCleanupJobs,
  onDeleteActiveJob,
  isSubmitting,
  isCleaningUp,
  isDeletingJob,
  actionError,
  actionNotice,
}: JobHeaderProps) {
  const [displayEta, setDisplayEta] = useState<number | null>(job?.eta_sec ?? null);

  useEffect(() => {
    setDisplayEta(job?.eta_sec ?? null);
  }, [job?.job_id, job?.eta_sec, job?.progress_pct, job?.status]);

  useEffect(() => {
    if (!job || job.status !== "analyzing" || job.eta_sec === null || job.eta_sec <= 0) {
      return;
    }
    const timer = window.setInterval(() => {
      setDisplayEta((prev) => (prev !== null && prev > 0 ? prev - 1 : prev));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [job?.job_id, job?.status, job?.eta_sec]);

  const missingHealth = health ? getMissingHealthItems(health) : [];
  const queueBadge = job ? getQueueBadgeText(job) : null;
  const formattedEta = formatEta(displayEta);
  const progressPct = job ? Math.max(0, Math.min(100, job.progress_pct)) : 0;
  const busy = isJobBusy(job);
  const showProgress = job !== null && (job.status === "queued" || job.status === "analyzing");
  const isWhisperStage =
    job !== null &&
    (job.stage_message.toLowerCase().includes("transkrip") ||
      job.stage_message.toLowerCase().includes("whisper"));

  return (
    <header className="studio-header">
      <div className="studio-header-top">
        <div className="brand-block">
          <h1 className="brand-title">PodClip</h1>
          <p className="brand-subtitle">
            Ekstrak momen podcast YouTube jadi klip vertikal 9:16 dengan subtitle per kata.
          </p>
        </div>

        <div className="header-actions">
          <button
            type="button"
            className="btn btn-secondary"
            onClick={onCleanupJobs}
            disabled={isCleaningUp}
          >
            {isCleaningUp ? "Membersihkan..." : "Bersihkan Job Lama"}
          </button>
          {job !== null && (
            <button
              type="button"
              className="btn btn-danger-outline"
              onClick={onDeleteActiveJob}
              disabled={isDeletingJob || busy}
              title={
                busy
                  ? "Job tidak dapat dihapus saat tugas worker masih aktif"
                  : "Hapus job aktif beserta file medianya"
              }
            >
              {isDeletingJob ? "Menghapus..." : "Hapus Job Aktif"}
            </button>
          )}
        </div>
      </div>

      <form className="url-form" onSubmit={onSubmitUrl}>
        <label htmlFor="youtube-url-input" className="sr-only">
          URL Video YouTube
        </label>
        <input
          id="youtube-url-input"
          name="youtube_url"
          type="url"
          className="url-input"
          placeholder="https://www.youtube.com/watch?v=..."
          value={urlInput}
          onChange={(e) => onUrlInputChange(e.target.value)}
          required
          autoComplete="off"
        />
        <button
          type="submit"
          className="btn btn-primary"
          disabled={isSubmitting || !urlInput.trim()}
        >
          {isSubmitting ? "Mengirim..." : "Analisis Podcast"}
        </button>
      </form>

      {healthError && (
        <div className="banner banner-danger" role="alert">
          <strong>Backend tidak terjangkau:</strong> {healthError}
        </div>
      )}

      {missingHealth.length > 0 && (
        <div className="banner banner-warn" role="alert">
          <strong>Prasyarat belum lengkap:</strong> {missingHealth.join(" | ")}.
        </div>
      )}

      {actionError && (
        <div className="banner banner-danger" role="alert">
          <strong>Gagal:</strong> {actionError}
        </div>
      )}

      {actionNotice && (
        <div className="banner banner-info" role="status">
          {actionNotice}
        </div>
      )}

      {job === null ? (
        <section className="empty-job-panel" aria-label="Mulai Analisis">
          <p className="empty-job-title">Belum ada job aktif.</p>
          <p className="empty-job-desc">
            Tempel tautan podcast YouTube di atas lalu klik Analisis Podcast untuk menemukan 3 sampai 5 klip terbaik.
          </p>
        </section>
      ) : (
        <section className="job-status-panel" aria-label="Status Job">
          <div className="job-status-row">
            <div className="status-badges">
              <span className={`status-pill status-pill-${job.status}`}>
                {job.status === "queued" && "Dalam Antrean"}
                {job.status === "analyzing" && "Menganalisis"}
                {job.status === "ready" && "Siap Dipreview"}
                {job.status === "failed" && "Analisis Gagal"}
              </span>
              {queueBadge && <span className="status-pill status-pill-queue">{queueBadge}</span>}
              <span className="job-id-label">ID: {job.job_id}</span>
            </div>
          </div>

          {showProgress && (
            <div className="progress-block">
              <div className="progress-meta">
                <span className="progress-stage">
                  {job.stage_message || "Menunggu antrean..."}
                </span>
                <span className="progress-numbers">
                  <span>{Math.round(progressPct)}%</span>
                  {formattedEta && (
                    <span className="eta-countdown">Estimasi sisa: {formattedEta}</span>
                  )}
                </span>
              </div>
              <div
                className="progress-track"
                role="progressbar"
                aria-valuenow={Math.round(progressPct)}
                aria-valuemin={0}
                aria-valuemax={100}
                aria-label="Progres analisis podcast"
              >
                <div className="progress-fill" style={{ width: `${progressPct}%` }} />
              </div>
              {isWhisperStage && health && (
                <p className="whisper-hint">
                  Transkripsi fallback menggunakan faster-whisper ({health.whisper_fallback_model}) secara lokal.
                </p>
              )}
            </div>
          )}

          {job.status === "failed" && (
            <div className="banner banner-danger" role="alert">
              <strong>Analisis gagal:</strong> {job.error || "Terjadi kesalahan saat memproses video."}
            </div>
          )}

          {(job.video_meta || job.video_summary) && (
            <div className="podcast-overview">
              {job.video_meta?.thumbnail_url && (
                <img
                  className="podcast-thumb"
                  src={job.video_meta.thumbnail_url}
                  alt={job.video_meta.title}
                />
              )}
              <div className="podcast-info">
                {job.video_meta && (
                  <>
                    <h2 className="podcast-title">{job.video_meta.title}</h2>
                    <div className="podcast-meta-line">
                      <span>Durasi: {formatTimestamp(job.video_meta.duration_sec)}</span>
                      <a
                        className="podcast-link"
                        href={job.youtube_url}
                        target="_blank"
                        rel="noreferrer"
                      >
                        Buka di YouTube
                      </a>
                    </div>
                  </>
                )}
                {job.video_summary && (
                  <p className="podcast-summary">{job.video_summary}</p>
                )}
              </div>
            </div>
          )}
        </section>
      )}
    </header>
  );
}
