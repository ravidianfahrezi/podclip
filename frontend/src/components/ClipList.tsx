import { formatTimestamp } from "../format";
import type { ClipItem, PrepareStatus, RenderStatus } from "../types";

export interface ClipListProps {
  clips: ClipItem[];
  selectedClipId: string | null;
  onSelectClip: (clip: ClipItem) => void;
}

const PREPARE_LABELS: Record<PrepareStatus, string> = {
  idle: "Siap disiapkan",
  queued: "Antrean siapkan",
  preparing: "Menyiapkan klip...",
  ready: "Preview siap",
  failed: "Gagal siapkan",
};

const RENDER_LABELS: Record<RenderStatus, string> = {
  idle: "",
  queued: "Antrean render",
  rendering: "Merender MP4...",
  ready: "MP4 siap",
  failed: "Render gagal",
};

export function ClipList({ clips, selectedClipId, onSelectClip }: ClipListProps) {
  if (clips.length === 0) {
    return (
      <section className="clip-list-empty" aria-label="Daftar Klip">
        <p>Belum ada kandidat klip tersedia untuk job ini.</p>
      </section>
    );
  }

  return (
    <section className="clip-list-section" aria-label="Kandidat Klip Podcast">
      <div className="section-heading-row">
        <h2 className="section-heading">Kandidat Klip ({clips.length})</h2>
        <p className="section-hint">Pilih salah satu klip untuk mengunduh segmen dan membuka preview 9:16.</p>
      </div>

      <div className="clip-grid">
        {clips.map((clip) => {
          const isActive = clip.clip_id === selectedClipId;
          const durationSec = Math.max(0, Math.round(clip.end_sec - clip.start_sec));
          const rangeLabel = `${formatTimestamp(clip.start_sec)} - ${formatTimestamp(clip.end_sec)}`;
          const renderLabel = RENDER_LABELS[clip.render_status];

          return (
            <article
              key={clip.clip_id}
              className={isActive ? "clip-card clip-card-active" : "clip-card"}
            >
              <div className="clip-card-top">
                <span className="clip-time-range">{rangeLabel}</span>
                <span className="clip-duration-badge">{durationSec} dtk</span>
              </div>

              <h3 className="clip-card-title">{clip.title}</h3>
              <p className="clip-card-summary">{clip.summary}</p>
              <p className="clip-card-reason">
                <strong>Alasan:</strong> {clip.reason}
              </p>

              <div className="clip-card-statuses">
                <span className={`status-pill status-pill-${clip.prepare_status}`}>
                  {PREPARE_LABELS[clip.prepare_status]}
                </span>
                {renderLabel && (
                  <span className={`status-pill status-pill-${clip.render_status}`}>
                    {renderLabel}
                  </span>
                )}
              </div>

              {clip.error && (
                <p className="clip-card-error" role="alert">
                  {clip.error}
                </p>
              )}

              <div className="clip-card-actions">
                <button
                  type="button"
                  className={isActive ? "btn btn-accent-active" : "btn btn-secondary"}
                  onClick={() => onSelectClip(clip)}
                  aria-pressed={isActive}
                >
                  {isActive ? "Aktif" : "Preview Klip"}
                </button>
              </div>
            </article>
          );
        })}
      </div>
    </section>
  );
}
