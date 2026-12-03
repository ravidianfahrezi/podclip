import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import {
  ApiError,
  cleanupJobs,
  createJob,
  deleteJob,
  getHealth,
  getJob,
  prepareClip,
  renderClip,
  type RenderClipBody,
} from "./api";
import { ClipList } from "./components/ClipList";
import { ClipStudio } from "./components/ClipStudio";
import { JobHeader } from "./components/JobHeader";
import { isJobBusy } from "./format";
import type { ClipItem, HealthResponse, JobState } from "./types";

const ACTIVE_JOB_STORAGE_KEY = "podclip_active_job_id";
const POLL_INTERVAL_MS = 1500;

function readInitialJobId(): string | null {
  try {
    const params = new URLSearchParams(window.location.search);
    const fromQuery = params.get("job")?.trim();
    if (fromQuery) {
      return fromQuery;
    }
  } catch {
    // Ignore URL errors in non-browser contexts.
  }
  try {
    const fromStorage = window.localStorage.getItem(ACTIVE_JOB_STORAGE_KEY)?.trim();
    return fromStorage || null;
  } catch {
    return null;
  }
}

function syncPersistedJobId(jobId: string | null): void {
  try {
    if (jobId) {
      window.localStorage.setItem(ACTIVE_JOB_STORAGE_KEY, jobId);
    } else {
      window.localStorage.removeItem(ACTIVE_JOB_STORAGE_KEY);
    }
  } catch {
    // Ignore localStorage failures in restricted environments.
  }

  try {
    const url = new URL(window.location.href);
    if (jobId) {
      url.searchParams.set("job", jobId);
    } else {
      url.searchParams.delete("job");
    }
    window.history.replaceState(null, "", url.toString());
  } catch {
    // Ignore history API failures.
  }
}

function pickRestoredClipId(job: JobState): string | null {
  const activeOrReady = job.clips.find(
    (c) =>
      c.prepare_status === "ready" ||
      c.prepare_status === "preparing" ||
      c.prepare_status === "queued" ||
      c.render_status === "rendering" ||
      c.render_status === "queued",
  );
  return activeOrReady ? activeOrReady.clip_id : null;
}

export function App() {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);
  const [activeJobId, setActiveJobId] = useState<string | null>(() => readInitialJobId());
  const [job, setJob] = useState<JobState | null>(null);
  const [selectedClipId, setSelectedClipId] = useState<string | null>(null);
  const [urlInput, setUrlInput] = useState<string>("");
  const [isSubmitting, setIsSubmitting] = useState<boolean>(false);
  const [isCleaningUp, setIsCleaningUp] = useState<boolean>(false);
  const [isDeletingJob, setIsDeletingJob] = useState<boolean>(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<string | null>(null);
  const prefilledJobIdRef = useRef<string | null>(null);
  const activeJobIdRef = useRef<string | null>(activeJobId);

  const setPersistedJob = useCallback((jobId: string | null) => {
    activeJobIdRef.current = jobId;
    setActiveJobId(jobId);
    syncPersistedJobId(jobId);
  }, []);

  useEffect(() => {
    let cancelled = false;
    getHealth()
      .then((res) => {
        if (!cancelled) {
          setHealth(res);
          setHealthError(null);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setHealthError(
            err instanceof Error ? err.message : "Gagal memeriksa status backend.",
          );
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const fetchJobState = useCallback(
    async (jobId: string): Promise<void> => {
      try {
        const fetched = await getJob(jobId);
        if (activeJobIdRef.current !== jobId) {
          return;
        }
        setJob(fetched);
        setActionError(null);
        if (fetched.youtube_url && prefilledJobIdRef.current !== fetched.job_id) {
          prefilledJobIdRef.current = fetched.job_id;
          setUrlInput((prev) => (prev.trim() ? prev : fetched.youtube_url));
        }
        setSelectedClipId((prev) => {
          if (prev && fetched.clips.some((c) => c.clip_id === prev)) {
            return prev;
          }
          return pickRestoredClipId(fetched);
        });
      } catch (err) {
        if (activeJobIdRef.current !== jobId) {
          return;
        }
        const message = err instanceof Error ? err.message : "Gagal mengambil status job.";
        if (err instanceof ApiError && err.status === 404) {
          setPersistedJob(null);
          setJob(null);
          setSelectedClipId(null);
          setActionNotice("Job sebelumnya tidak ditemukan atau sudah dibersihkan.");
          setActionError(null);
          return;
        }
        setActionError(message);
      }
    },
    [setPersistedJob],
  );

  useEffect(() => {
    if (!activeJobId) {
      return;
    }
    syncPersistedJobId(activeJobId);
    let cancelled = false;
    void (async () => {
      if (!cancelled) {
        await fetchJobState(activeJobId);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [activeJobId, fetchJobState]);

  const shouldPoll = Boolean(activeJobId && (job === null || isJobBusy(job)));

  useEffect(() => {
    if (!activeJobId || !shouldPoll) {
      return;
    }
    const intervalId = window.setInterval(() => {
      void fetchJobState(activeJobId);
    }, POLL_INTERVAL_MS);
    return () => window.clearInterval(intervalId);
  }, [activeJobId, shouldPoll, fetchJobState]);

  const handleSubmitUrl = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const trimmed = urlInput.trim();
    if (!trimmed || isSubmitting) {
      return;
    }

    setIsSubmitting(true);
    setActionError(null);
    setActionNotice(null);
    try {
      const created = await createJob(trimmed);
      setSelectedClipId(null);
      setJob(null);
      setPersistedJob(created.job_id);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Gagal membuat job analisis.");
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleCleanupJobs = async () => {
    setIsCleaningUp(true);
    setActionError(null);
    setActionNotice(null);
    try {
      const res = await cleanupJobs();
      if (activeJobId && res.deleted_job_ids.includes(activeJobId)) {
        setPersistedJob(null);
        setJob(null);
        setSelectedClipId(null);
      }
      setActionNotice(
        res.deleted_job_ids.length > 0
          ? `${res.deleted_job_ids.length} job lama berhasil dibersihkan.`
          : "Tidak ada job lama yang melewati batas retensi.",
      );
    } catch (err) {
      setActionError(
        err instanceof Error ? err.message : "Gagal membersihkan job lama.",
      );
    } finally {
      setIsCleaningUp(false);
    }
  };

  const handleDeleteActiveJob = async () => {
    if (!activeJobId || isDeletingJob) {
      return;
    }
    setIsDeletingJob(true);
    setActionError(null);
    setActionNotice(null);
    try {
      await deleteJob(activeJobId);
      setPersistedJob(null);
      setJob(null);
      setSelectedClipId(null);
      setActionNotice("Job aktif berhasil dihapus.");
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Gagal menghapus job aktif.");
    } finally {
      setIsDeletingJob(false);
    }
  };

  const triggerPrepareClip = async (clipId: string) => {
    if (!job) {
      return;
    }
    const targetJobId = job.job_id;
    setActionError(null);
    setJob((prev) =>
      prev && prev.job_id === targetJobId
        ? {
            ...prev,
            clips: prev.clips.map((c) =>
              c.clip_id === clipId
                ? { ...c, prepare_status: "preparing", error: null }
                : c,
            ),
          }
        : prev,
    );
    try {
      await prepareClip(targetJobId, clipId);
      await fetchJobState(targetJobId);
    } catch (err) {
      const message = err instanceof Error ? err.message : "Gagal menyiapkan klip.";
      setActionError(message);
      await fetchJobState(targetJobId);
    }
  };

  const handleSelectClip = (clip: ClipItem) => {
    setSelectedClipId(clip.clip_id);
    if (clip.prepare_status === "idle" || clip.prepare_status === "failed") {
      void triggerPrepareClip(clip.clip_id);
    }
  };

  const handleRenderClip = async (clipId: string, body: RenderClipBody) => {
    if (!job) {
      return;
    }
    const targetJobId = job.job_id;
    const previousClip = job.clips.find((c) => c.clip_id === clipId) ?? null;
    setActionError(null);
    setJob((prev) =>
      prev && prev.job_id === targetJobId
        ? {
            ...prev,
            clips: prev.clips.map((c) =>
              c.clip_id === clipId
                ? {
                    ...c,
                    render_status: "rendering",
                    framing_mode: body.framing_mode,
                    trim_start_sec: body.trim_start_sec,
                    trim_end_sec: body.trim_end_sec,
                    words: body.words,
                    error: null,
                  }
                : c,
            ),
          }
        : prev,
    );
    try {
      await renderClip(targetJobId, clipId, body);
      await fetchJobState(targetJobId);
    } catch (err) {
      if (previousClip) {
        setJob((prev) =>
          prev && prev.job_id === targetJobId
            ? {
                ...prev,
                clips: prev.clips.map((c) =>
                  c.clip_id === clipId ? previousClip : c,
                ),
              }
            : prev,
        );
      }
      await fetchJobState(targetJobId);
      throw err;
    }
  };

  const selectedClip =
    job?.clips.find((clip) => clip.clip_id === selectedClipId) ?? null;

  return (
    <div className="app-shell">
      <JobHeader
        health={health}
        healthError={healthError}
        job={job}
        urlInput={urlInput}
        onUrlInputChange={setUrlInput}
        onSubmitUrl={handleSubmitUrl}
        onCleanupJobs={handleCleanupJobs}
        onDeleteActiveJob={handleDeleteActiveJob}
        isSubmitting={isSubmitting}
        isCleaningUp={isCleaningUp}
        isDeletingJob={isDeletingJob}
        actionError={actionError}
        actionNotice={actionNotice}
      />

      <main className="app-main">
        {job && job.status === "ready" && (
          <ClipList
            clips={job.clips}
            selectedClipId={selectedClipId}
            onSelectClip={handleSelectClip}
          />
        )}

        {job && selectedClip && (
          <ClipStudio
            jobId={job.job_id}
            clip={selectedClip}
            queuePending={job.queue_pending}
            onPrepareClip={(clipId) => void triggerPrepareClip(clipId)}
            onRenderClip={handleRenderClip}
          />
        )}
      </main>
    </div>
  );
}

export default App;
