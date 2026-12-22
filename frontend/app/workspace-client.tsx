"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Workspace from "./workspace";
import type { AutomationStatus, Decision, WorkspaceData } from "./types";

type AutomationAction = "start" | "pause" | "resume";

async function api<T>(path: string, init?: RequestInit): Promise<T> {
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
  return body as T;
}

function errorLabel(error: unknown) {
  return error instanceof Error ? error.message : "The agent could not be reached.";
}

export default function WorkspaceClient() {
  const [data, setData] = useState<WorkspaceData>();
  const [automation, setAutomation] = useState<AutomationStatus>();
  const [dataError, setDataError] = useState("");
  const [automationError, setAutomationError] = useState("");
  const [pending, setPending] = useState<AutomationAction | null>(null);
  const [actionError, setActionError] = useState("");
  const activeRequest = useRef<AbortController | null>(null);

  const refresh = useCallback(async () => {
    activeRequest.current?.abort();
    const request = new AbortController();
    activeRequest.current = request;
    const init = { signal: request.signal };
    const [workspaceResult, automationResult] = await Promise.allSettled([
      api<WorkspaceData>("workspace", init),
      api<AutomationStatus>("automation/status", init),
    ]);
    if (request.signal.aborted) return;
    activeRequest.current = null;

    if (workspaceResult.status === "fulfilled") {
      setData(workspaceResult.value);
      setDataError("");
    } else {
      setDataError(errorLabel(workspaceResult.reason));
    }
    if (automationResult.status === "fulfilled") {
      setAutomation(automationResult.value);
      setAutomationError("");
    } else {
      setAutomationError(errorLabel(automationResult.reason));
    }
  }, []);

  useEffect(() => {
    void refresh();
    function poll() {
      if (document.visibilityState === "visible" && !activeRequest.current) void refresh();
    }
    const timer = window.setInterval(poll, 5000);
    document.addEventListener("visibilitychange", poll);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", poll);
      activeRequest.current?.abort();
    };
  }, [refresh]);

  async function resolve(id: string, decision: Decision) {
    await api(`reviews/${encodeURIComponent(id)}/resolve`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(decision),
    });
    await refresh();
  }

  async function changeAutomation(action: AutomationAction) {
    setPending(action);
    setActionError("");
    try {
      await api(`automation/${action}`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: "{}",
      });
      await refresh();
    } catch (error) {
      setActionError(errorLabel(error));
    } finally {
      setPending(null);
    }
  }

  return (
    <Workspace
      {...data}
      loading={!data && !dataError}
      connected={Boolean(data) && !dataError}
      error={dataError}
      onRetry={refresh}
      onDecision={dataError ? undefined : resolve}
      automation={automation}
      automationError={automationError}
      automationPending={pending}
      automationActionError={actionError}
      onAutomationAction={changeAutomation}
    />
  );
}
