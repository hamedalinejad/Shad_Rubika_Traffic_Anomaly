let dashboardApiToken: string | null = null;

async function apiFetch(url: string, init: RequestInit): Promise<Response> {
  const send = () => {
    const headers = new Headers(init.headers || {});
    if (dashboardApiToken && url.startsWith("/api/core/")) {
      headers.set("Authorization", `Bearer ${dashboardApiToken}`);
    }
    return fetch(url, { ...init, headers });
  };

  let response = await send();
  if (response.status === 401 && url.startsWith("/api/core/") && typeof window !== "undefined") {
    dashboardApiToken = null;
    const supplied = window.prompt("This Core API requires a dashboard access token. Enter DASHBOARD_API_TOKEN:");
    if (supplied && supplied.trim()) {
      dashboardApiToken = supplied.trim();
      response = await send();
    }
  }
  return response;
}

export async function fetchJson<T>(
  url: string,
  signal?: AbortSignal,
  options: { allowUnhealthy?: boolean } = {},
): Promise<T> {
  const response = await apiFetch(url, {
    cache: "no-store",
    headers: { Accept: "application/json" },
    signal,
  });

  const raw = await response.text();
  let payload: unknown;

  try {
    payload = JSON.parse(raw);
  } catch {
    const preview = raw.trimStart().slice(0, 40).toLowerCase();
    if (preview.startsWith("<!doctype") || preview.startsWith("<html")) {
      throw new Error(
        "API returned HTML instead of JSON. Start web-dashboard/server.py and check the URL.",
      );
    }
    throw new Error(`Invalid JSON response (HTTP ${response.status}).`);
  }

  const healthPayload =
    typeof payload === "object" &&
    payload !== null &&
    "ok" in payload;

  if (!response.ok && !(options.allowUnhealthy && healthPayload)) {
    const errorMessage =
      typeof payload === "object" &&
      payload !== null &&
      "error" in payload &&
      typeof payload.error === "string"
        ? payload.error
        : `Request failed with HTTP ${response.status}.`;
    throw new Error(errorMessage);
  }

  return payload as T;
}

export function errorMessage(reason: unknown): string {
  if (reason instanceof Error) return reason.message;
  return "Unknown API error.";
}

export function isAbortError(reason: unknown): boolean {
  return reason instanceof DOMException && reason.name === "AbortError";
}


export async function postJson<T>(
  url: string,
  body: unknown,
  signal?: AbortSignal,
): Promise<T> {
  const response = await apiFetch(url, {
    method: "POST",
    cache: "no-store",
    headers: {
      Accept: "application/json",
      "Content-Type": "application/json",
    },
    body: JSON.stringify(body ?? {}),
    signal,
  });

  const raw = await response.text();
  let payload: unknown;
  try {
    payload = JSON.parse(raw);
  } catch {
    const preview = raw.trimStart().slice(0, 40).toLowerCase();
    if (preview.startsWith("<!doctype") || preview.startsWith("<html")) {
      throw new Error(
        "API returned HTML instead of JSON. Start web-dashboard/server.py and check the URL.",
      );
    }
    throw new Error(`Invalid JSON response (HTTP ${response.status}).`);
  }

  if (!response.ok) {
    const errorMessage =
      typeof payload === "object" &&
      payload !== null &&
      "error" in payload &&
      typeof (payload as { error?: unknown }).error === "string"
        ? String((payload as { error: string }).error)
        : `Request failed with HTTP ${response.status}.`;
    throw new Error(errorMessage);
  }

  return payload as T;
}


/** PHASE D formal APIs */
export async function fetchSeriesList(): Promise<any> {
  const res = await fetch('/api/series');
  if (!res.ok) throw new Error(`series ${res.status}`);
  return res.json();
}

export async function fetchSeriesPoints(seriesId: string, limit = 200): Promise<any> {
  const qs = new URLSearchParams({ series_id: seriesId, limit: String(limit) });
  const res = await fetch(`/api/points?${qs}`);
  if (!res.ok) throw new Error(`points ${res.status}`);
  return res.json();
}

export async function fetchMonitorStatus(): Promise<any> {
  const res = await fetch('/api/core/monitor-status');
  if (!res.ok) throw new Error(`monitor-status ${res.status}`);
  return res.json();
}


export async function fetchEvaluations(params: Record<string, string | number | undefined> = {}): Promise<any> {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "") qs.set(k, String(v));
  }
  const res = await fetch(`/api/core/evaluations?${qs}`);
  if (!res.ok) throw new Error(`evaluations ${res.status}`);
  return res.json();
}

export async function fetchBaselines(seriesId?: string): Promise<any> {
  const qs = seriesId ? `?series_id=${encodeURIComponent(seriesId)}` : "";
  const res = await fetch(`/api/core/baselines${qs}`);
  if (!res.ok) throw new Error(`baselines ${res.status}`);
  return res.json();
}

export async function postBaselineBuild(seriesId: string): Promise<any> {
  const res = await fetch("/api/core/baselines/build", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({ series_id: seriesId }),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `build ${res.status}`);
  return data;
}

export async function postBaselineActivate(seriesId: string, baselineId: string): Promise<any> {
  const res = await fetch("/api/core/baselines/activate", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({ series_id: seriesId, baseline_id: baselineId }),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `activate ${res.status}`);
  return data;
}

export async function fetchRulesConfig(): Promise<any> {
  const res = await fetch("/api/core/rules-config");
  if (!res.ok) throw new Error(`rules-config ${res.status}`);
  return res.json();
}

export async function postRulesConfig(rules: unknown, expectedRevision: string): Promise<any> {
  const res = await fetch("/api/core/rules-config", {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({ rules, expected_revision: expectedRevision }),
  });
  const data = await res.json().catch(() => ({}));
  if (res.status === 409) {
    const err = new Error(data.error || "revision_mismatch") as Error & { status?: number; payload?: unknown };
    err.status = 409;
    err.payload = data;
    throw err;
  }
  if (!res.ok) throw new Error(data.error || `rules-config ${res.status}`);
  return data;
}
