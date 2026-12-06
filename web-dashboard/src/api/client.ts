/** PHASE D formal API client — retired legacy core endpoints are not called. */

let dashboardApiToken = "";

export function setDashboardApiToken(value: string): void {
  dashboardApiToken = String(value || "").trim();
}

function requestHeaders(initial: HeadersInit = {}): Headers {
  const headers = new Headers(initial);
  if (dashboardApiToken) headers.set("Authorization", "Bearer " + dashboardApiToken);
  return headers;
}

export function errorMessage(reason: unknown): string {
  if (reason instanceof Error) return reason.message;
  return "Unknown API error.";
}

async function parseJson(response: Response): Promise<any> {
  const raw = await response.text();
  try {
    return JSON.parse(raw);
  } catch {
    const preview = raw.trimStart().slice(0, 40).toLowerCase();
    if (preview.startsWith("<!doctype") || preview.startsWith("<html")) {
      throw new Error(
        "API returned HTML instead of JSON. Start web-dashboard/server.py and check the URL.",
      );
    }
    throw new Error(`Invalid JSON response (HTTP ${response.status}).`);
  }
}

function createRequestSignal(
  externalSignal?: AbortSignal,
  timeoutMs = 30_000,
): { signal: AbortSignal; dispose: () => void } {
  const controller = new AbortController();
  const timeout = window.setTimeout(
    () => controller.abort(new Error(`API request timed out after ${timeoutMs} ms.`)),
    timeoutMs,
  );
  const relayAbort = () => controller.abort(externalSignal?.reason);
  if (externalSignal) {
    if (externalSignal.aborted) relayAbort();
    else externalSignal.addEventListener("abort", relayAbort, { once: true });
  }
  return {
    signal: controller.signal,
    dispose: () => {
      window.clearTimeout(timeout);
      externalSignal?.removeEventListener("abort", relayAbort);
    },
  };
}

export async function fetchJson<T = any>(url: string, signal?: AbortSignal): Promise<T> {
  const request = createRequestSignal(signal);
  try {
    const response = await fetch(url, {
      method: "GET",
      cache: "no-store",
      headers: requestHeaders({ Accept: "application/json" }),
      signal: request.signal,
    });
    const payload = await parseJson(response);
    if (!response.ok) {
      const msg =
        typeof payload === "object" && payload && "error" in payload
          ? String((payload as { error: string }).error)
          : `Request failed with HTTP ${response.status}.`;
      throw new Error(msg);
    }
    return payload as T;
  } finally {
    request.dispose();
  }
}

export async function postJson<T = any>(url: string, body: unknown, signal?: AbortSignal, timeoutMs = 30_000): Promise<T> {
  const request = createRequestSignal(signal, timeoutMs);
  try {
    const response = await fetch(url, {
      method: "POST",
      cache: "no-store",
      headers: requestHeaders({
        Accept: "application/json",
        "Content-Type": "application/json",
      }),
      body: JSON.stringify(body ?? {}),
      signal: request.signal,
    });
    const payload = await parseJson(response);
    if (!response.ok) {
      const err = new Error(
        typeof payload === "object" && payload && "error" in payload
          ? String((payload as { error: string }).error)
          : `Request failed with HTTP ${response.status}.`,
      ) as Error & { status?: number; payload?: unknown };
      err.status = response.status;
      err.payload = payload;
      throw err;
    }
    return payload as T;
  } finally {
    request.dispose();
  }
}

export async function fetchSeriesList(): Promise<any> {
  return fetchJson("/api/series");
}

export async function fetchSeriesPoints(seriesId: string, limit = 200): Promise<any> {
  const qs = new URLSearchParams({ series_id: seriesId, limit: String(limit) });
  return fetchJson(`/api/points?${qs}`);
}


export async function fetchDcnDashboard(limit = 180): Promise<any> {
  const qs = new URLSearchParams({ limit: String(limit) });
  return fetchJson("/api/dcn/dashboard?" + qs.toString());
}


export async function fetchMciWanDashboard(limit = 180): Promise<any> {
  const qs = new URLSearchParams({ limit: String(limit) });
  return fetchJson("/api/mci-wan/dashboard?" + qs.toString());
}

export async function fetchSourceDashboard(source: "keyhan-users" | "shad-rubika", limit = 180): Promise<any> {
  const qs = new URLSearchParams({ source, limit: String(limit) });
  return fetchJson("/api/source-dashboard?" + qs.toString());
}

export async function fetchMonitorStatus(): Promise<any> {
  return fetchJson("/api/core/monitor-status");
}

export async function fetchEvaluations(
  params: Record<string, string | number | undefined> = {},
): Promise<any> {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && String(v) !== "") qs.set(k, String(v));
  }
  return fetchJson(`/api/core/evaluations?${qs}`);
}

export async function fetchBaselineCurves(
  seriesTimestamps: Record<string, number[]>,
): Promise<any> {
  return postJson("/api/core/baseline-curves", { series_timestamps: seriesTimestamps });
}

export async function fetchBaselines(seriesId?: string): Promise<any> {
  const qs = seriesId ? `?series_id=${encodeURIComponent(seriesId)}` : "";
  return fetchJson(`/api/core/baselines${qs}`);
}

export async function postBaselineActivate(seriesId: string, baselineId: string): Promise<any> {
  return postJson("/api/core/baselines/activate", {
    series_id: seriesId,
    baseline_id: baselineId,
  });
}

export async function fetchRulesConfig(): Promise<any> {
  return fetchJson("/api/core/rules-config");
}

export async function postRulesConfig(
  rules: unknown,
  expectedRevision: string,
  signal?: AbortSignal,
): Promise<any> {
  // Use the shared request path so Rule Studio receives the same timeout,
  // abort handling, auth headers, and structured HTTP errors as every other API.
  return postJson(
    "/api/core/rules-config",
    { rules, expected_revision: expectedRevision },
    signal,
  );
}


export async function fetchHistoryInfo(): Promise<any> {
  return fetchJson("/api/history/info");
}

export async function fetchHistoryStatus(): Promise<any> {
  return fetchJson("/api/history/status");
}

export async function fetchHistoryCollections(limit = 100): Promise<any> {
  return fetchJson(`/api/history/collections?limit=${encodeURIComponent(String(limit))}`);
}

export async function fetchHistoryCollection(date: string, runId: string): Promise<any> {
  return fetchJson(
    `/api/history/collections/${encodeURIComponent(date)}/${encodeURIComponent(runId)}`,
  );
}

export async function postHistoryStart(days: number, seriesIds?: string[]): Promise<any> {
  return postJson("/api/history/start", { days, ...(seriesIds?.length ? { series_ids: seriesIds } : {}) });
}

export async function postHistoryStop(): Promise<any> {
  return postJson("/api/history/stop", {});
}

export async function fetchManagedHistories(): Promise<any> {
  return fetchJson("/api/history/manage");
}

export async function fetchManagedHistoryDetail(date: string, runId: string): Promise<any> {
  const qs = new URLSearchParams({ date, run_id: runId });
  return fetchJson("/api/history/manage/detail?" + qs.toString());
}

export async function postHistoryMerge(payload: {
  date_a: string; run_a: string; date_b: string; run_b: string; name: string;
}): Promise<any> {
  return postJson("/api/history/manage/merge", payload);
}

export async function postHistoryDelete(date: string, runId: string): Promise<any> {
  return postJson("/api/history/manage/delete", { date, run_id: runId });
}


export async function fetchBaselineBuilderInfo(): Promise<any> {
  return fetchJson("/api/baselines/builder/info");
}

export async function fetchBaselineBuilderStatus(): Promise<any> {
  return fetchJson("/api/baselines/builder/status");
}

export async function fetchBaselineBuilderRuns(limit = 100): Promise<any> {
  return fetchJson(`/api/baselines/builder/runs?limit=${encodeURIComponent(String(limit))}`);
}

export async function fetchBaselineBuilderRun(date: string, runId: string): Promise<any> {
  return fetchJson(
    `/api/baselines/builder/runs/${encodeURIComponent(date)}/${encodeURIComponent(runId)}`,
  );
}

export async function postBaselineBuilderStart(payload: {
  mode: "selected_history";
  history_collection_id: string;
  window_days: number;
  min_samples_ready: number;
}): Promise<any> {
  return postJson("/api/baselines/builder/start", payload);
}

export async function postBaselineBuilderStop(): Promise<any> {
  return postJson("/api/baselines/builder/stop", {});
}

export async function fetchCollectorConfig(): Promise<any> {
  return fetchJson("/api/collector/config");
}

export async function postCollectorConfig(expectedRevision: string, changes: Array<{
  series_id: string;
  enabled?: boolean;
  warn_after_seconds?: number;
  warn_after_cycles?: number;
  error_after_seconds?: number;
  error_after_cycles?: number;
}>): Promise<any> {
  return postJson("/api/collector/config", { expected_revision: expectedRevision, changes });
}

export async function fetchCollectorStatus(): Promise<any> {
  return fetchJson("/api/collector/status");
}


export async function postShutdown(): Promise<any> {
  return postJson("/api/system/shutdown", {});
}

export async function fetchGraphImportInfo(): Promise<any> { return fetchJson("/api/graph-import/info"); }
export async function postGraphCsvImport(graphId: string, csvText: string): Promise<any> { return postJson("/api/graph-import/csv", { graph_id: graphId, csv_text: csvText }); }


export async function fetchBaselineV4Info(): Promise<any> {
  return fetchJson("/api/baseline-v4/info");
}

export async function fetchBaselineV4Raw(seriesIds: string[], limit = 180): Promise<any> {
  const qs = new URLSearchParams({ limit: String(limit) });
  for (const seriesId of seriesIds) qs.append("series_id", seriesId);
  return fetchJson("/api/baseline-v4/raw?" + qs.toString());
}
export async function fetchBaselineV4Runs(graphId: string): Promise<any> {
  return fetchJson("/api/baseline-v4/runs?graph_id=" + encodeURIComponent(graphId));
}
export async function postBaselineV4Build(graphIds: string[], minPoints = 1000): Promise<any> {
  return postJson("/api/baseline-v4/build", { graph_ids: graphIds, min_points: minPoints });
}
export async function fetchBaselineV4BuildJob(jobId: string): Promise<any> {
  return fetchJson("/api/baseline-v4/build-jobs/" + encodeURIComponent(jobId));
}
export async function fetchLatestBaselineV4BuildJob(): Promise<any> {
  return fetchJson("/api/baseline-v4/build-jobs/latest");
}

export async function postBaselineV4HistoryBackfill(graphIds: string[]): Promise<any> {
  return postJson("/api/baseline-v4/history-backfill", { graph_ids: graphIds });
}
export async function fetchBaselineV4HistoryBackfillJob(jobId: string): Promise<any> {
  return fetchJson("/api/baseline-v4/history-backfill/jobs/" + encodeURIComponent(jobId));
}
export async function fetchLatestBaselineV4HistoryBackfill(): Promise<any> {
  return fetchJson("/api/baseline-v4/history-backfill/latest");
}

export async function fetchBaselineV4Overlay(seriesTimestamps: Record<string, number[]>): Promise<any> {
  // A static artifact lookup is small and must never behave like a long-running replay job.
  return postJson("/api/baseline-v4/live", { series_timestamps: seriesTimestamps }, undefined, 8_000);
}

export async function fetchForecastRegistry(): Promise<any> {
  return fetchJson("/api/forecast/registry");
}

export async function fetchForecastLive(seriesIds: string[], limit = 180): Promise<any> {
  const qs = new URLSearchParams({ limit: String(limit) });
  for (const seriesId of seriesIds) qs.append("series_id", seriesId);
  return fetchJson("/api/forecast/live?" + qs.toString());
}
