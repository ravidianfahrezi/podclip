import type {
  FramingMode,
  HealthResponse,
  JobState,
  WordToken,
} from "./types";

export interface PrepareClipBody {
  start_sec?: number;
  end_sec?: number;
}

export interface RenderClipBody {
  framing_mode: FramingMode;
  trim_start_sec: number;
  trim_end_sec: number;
  words: WordToken[];
}

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...init?.headers,
    },
  });

  if (!res.ok) {
    let message = `HTTP ${res.status}`;
    try {
      const payload = (await res.json()) as { detail?: unknown };
      if (typeof payload.detail === "string" && payload.detail.trim()) {
        message = payload.detail;
      }
    } catch {
      // Keep status message when response body is not JSON.
    }
    throw new ApiError(res.status, message);
  }

  return (await res.json()) as T;
}

export function getHealth(): Promise<HealthResponse> {
  return request<HealthResponse>("/api/health");
}

export function listJobs(): Promise<JobState[]> {
  return request<JobState[]>("/api/jobs");
}

export function createJob(
  youtubeUrl: string,
): Promise<{ job_id: string; status: string }> {
  return request<{ job_id: string; status: string }>("/api/jobs", {
    method: "POST",
    body: JSON.stringify({ youtube_url: youtubeUrl }),
  });
}

export function getJob(jobId: string): Promise<JobState> {
  return request<JobState>(`/api/jobs/${encodeURIComponent(jobId)}`);
}

export function deleteJob(jobId: string): Promise<{ deleted: string }> {
  return request<{ deleted: string }>(`/api/jobs/${encodeURIComponent(jobId)}`, {
    method: "DELETE",
  });
}

export function cleanupJobs(
  olderThanHours?: number,
): Promise<{ deleted_job_ids: string[] }> {
  return request<{ deleted_job_ids: string[] }>("/api/jobs/cleanup", {
    method: "POST",
    body: JSON.stringify(
      olderThanHours === undefined ? {} : { older_than_hours: olderThanHours },
    ),
  });
}

export function prepareClip(
  jobId: string,
  clipId: string,
  body?: PrepareClipBody,
): Promise<{ clip_id: string; prepare_status: string }> {
  return request<{ clip_id: string; prepare_status: string }>(
    `/api/jobs/${encodeURIComponent(jobId)}/clips/${encodeURIComponent(clipId)}/prepare`,
    {
      method: "POST",
      body: body ? JSON.stringify(body) : undefined,
    },
  );
}

export function renderClip(
  jobId: string,
  clipId: string,
  body: RenderClipBody,
): Promise<{ clip_id: string; render_status: string }> {
  return request<{ clip_id: string; render_status: string }>(
    `/api/jobs/${encodeURIComponent(jobId)}/clips/${encodeURIComponent(clipId)}/render`,
    {
      method: "POST",
      body: JSON.stringify(body),
    },
  );
}
