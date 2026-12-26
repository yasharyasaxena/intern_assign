"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Workspace from "./workspace";
import { api, errorLabel, jsonPost } from "./workspace-api";
import type { AutomationHealth, AutomationStatus, Decision, FailedJob, WorkspaceData } from "./types";

type AutomationAction = "start" | "pause" | "resume";

export default function WorkspaceClient() {
  const [data, setData] = useState<WorkspaceData>();
  const [automation, setAutomation] = useState<AutomationStatus>();
  const [dataError, setDataError] = useState("");
  const [automationError, setAutomationError] = useState("");
  const [health, setHealth] = useState<AutomationHealth>();
  const [healthError, setHealthError] = useState("");
  const [pending, setPending] = useState<AutomationAction | null>(null);
  const [actionError, setActionError] = useState("");
  const activeRequest = useRef<AbortController | null>(null);

  const refresh = useCallback(async () => {
    activeRequest.current?.abort();
    const request = new AbortController();
    activeRequest.current = request;
    const init = { signal: request.signal };
    const [workspaceResult, automationResult, healthResult] = await Promise.allSettled([
      api<WorkspaceData>("workspace", init),
      api<AutomationStatus>("automation/status", init),
      api<AutomationHealth>("automation/health", init),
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
    if (healthResult.status === "fulfilled") {
      setHealth(healthResult.value);
      setHealthError("");
    } else {
      setHealthError(errorLabel(healthResult.reason));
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
    await api(`reviews/${encodeURIComponent(id)}/resolve`, jsonPost(decision));
    await refresh();
  }

  async function changeAutomation(action: AutomationAction) {
    setPending(action);
    setActionError("");
    try {
      await api(`automation/${action}`, jsonPost());
      await refresh();
    } catch (error) {
      setActionError(errorLabel(error));
    } finally {
      setPending(null);
    }
  }

  async function retryJob({ id, direction }: FailedJob) {
    await api(`automation/jobs/${direction}/${encodeURIComponent(id)}/retry`, jsonPost());
    await refresh();
  }

  async function dismissReply({ id }: FailedJob) {
    await api(`automation/jobs/inbound/${encodeURIComponent(id)}/dismiss`, jsonPost());
    await refresh();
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
      health={health}
      healthError={healthError}
      onRetryJob={retryJob}
      onDismissReply={dismissReply}
      automationPending={pending}
      automationActionError={actionError}
      onAutomationAction={changeAutomation}
    />
  );
}
