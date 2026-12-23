export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api/v1/${path}`, {
    ...init,
    cache: "no-store",
    headers: { accept: "application/json", ...init?.headers },
  });
  const body = response.status === 204 ? null : await response.json().catch(() => null);
  if (!response.ok) {
    const detail = body?.detail;
    const validation = Array.isArray(detail)
      ? detail.map((item) => typeof item?.msg === "string" ? item.msg : "").filter(Boolean).join(" ")
      : "";
    throw new Error(typeof detail === "string" ? detail : validation || "The agent request failed.");
  }
  if (body === null && response.status !== 204) throw new Error("The agent returned an invalid response.");
  return body as T;
}

export function errorLabel(error: unknown) {
  return error instanceof Error ? error.message : "The agent could not be reached.";
}

export function jsonPost(payload: object = {}): RequestInit {
  return {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  };
}
