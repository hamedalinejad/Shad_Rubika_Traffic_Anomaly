export async function fetchJson<T>(
  url: string,
  signal?: AbortSignal,
  options: { allowUnhealthy?: boolean } = {},
): Promise<T> {
  const response = await fetch(url, {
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
  const response = await fetch(url, {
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
