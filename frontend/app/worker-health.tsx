"use client";

import { useState } from "react";
import { timeLabel } from "./presentation";
import type { AutomationHealth, FailedJob } from "./types";
import { errorLabel } from "./workspace-api";

export default function WorkerHealth({ health, error, onRefresh, onRetry, onDismiss }: {
  health?: AutomationHealth;
  error?: string;
  onRefresh?: () => Promise<void>;
  onRetry?: (job: FailedJob) => Promise<void>;
  onDismiss?: (job: FailedJob) => Promise<void>;
}) {
  const [busy, setBusy] = useState("");
  const [result, setResult] = useState<{ key: string; error?: string; message?: string }>();

  async function runJobAction(job: FailedJob, action: "retry" | "dismiss") {
    const key = job.direction + job.id;
    const handler = action === "retry" ? onRetry : onDismiss;
    if (!handler) return;
    if (action === "dismiss" && !window.confirm("Dismiss this failed reply and release its reminder hold?")) return;
    setBusy(key + action);
    setResult(undefined);
    try {
      await handler(job);
      setResult({ key, message: action === "retry" ? "Job queued for retry." : "Failed reply dismissed." });
    } catch (cause) {
      setResult({ key, error: errorLabel(cause) });
    } finally {
      setBusy("");
    }
  }

  return (
    <section className="surface worker-health" aria-label="Worker health">
      <div className="section-header"><h2>Worker health</h2>{error && onRefresh && <button type="button" className="button" onClick={() => void onRefresh()}>Retry health check</button>}</div>
      {error && <div className="detail-section form-error" role="alert">{error}</div>}
      {!error && !health && <div className="detail-section muted" role="status">Loading worker health...</div>}
      {health && (
        <>
          <dl className="invoice-facts automation-facts">
            <div><dt>Scheduler status</dt><dd className="worker-state">{health.worker.state}</dd></div>
            <div><dt>Last heartbeat</dt><dd>{timeLabel(health.worker.lastHeartbeat)}</dd></div>
            <div><dt>Last successful run</dt><dd>{timeLabel(health.worker.lastSuccess)}</dd></div>
            <div><dt>Pending replies</dt><dd>{health.pendingReplies}</dd></div>
            {health.replyWorker && <>
              <div><dt>Reply worker status</dt><dd className="worker-state">{health.replyWorker.state}</dd></div>
              <div><dt>Last successful reply worker run</dt><dd>{timeLabel(health.replyWorker.lastSuccess)}</dd></div>
              <div><dt>Active replies</dt><dd>{health.activeReplies}</dd></div>
              <div><dt>Oldest pending reply</dt><dd>{health.oldestPendingReplySeconds == null ? "—" : `${health.oldestPendingReplySeconds}s`}</dd></div>
            </>}
            <div><dt>Emails accepted</dt><dd>{health.sentEmails}</dd></div>
            <div><dt>Failed jobs</dt><dd>{health.failedInbound + health.failedOutbound}</dd></div>
          </dl>
          {health.worker.lastError && <p className="detail-section form-error">{health.worker.lastError}</p>}
          {health.replyWorker?.lastError && <p className="detail-section form-error">{health.replyWorker.lastError}</p>}
          <div className="detail-section">
            <h3>Failed jobs</h3>
            {health.failedJobs.length === 0 ? <p className="muted">No failed jobs.</p> : (
              <ul className="failed-jobs">
                {health.failedJobs.map((job) => {
                  const key = job.direction + job.id;
                  return (
                    <li key={key}>
                      <div>
                        <strong>{job.direction === "inbound" ? "Customer reply" : "Outbound email"}{job.invoiceNumber && ` · ${job.invoiceNumber}`}</strong>
                        <p>{job.reason}</p>
                        {Boolean(job.affectedInvoices?.length) && <p>Reminders held for {job.affectedInvoices?.join(", ")}</p>}
                        {result?.key === key && result.error && <p className="form-error" role="alert">{result.error}</p>}
                      </div>
                      <div>
                        {job.retryable && onRetry && <button type="button" className="button" disabled={Boolean(error || busy)} onClick={() => void runJobAction(job, "retry")}>{busy === key + "retry" ? "Queuing..." : "Retry job"}</button>}
                        {job.dismissible && onDismiss && <button type="button" className="button" disabled={Boolean(error || busy)} onClick={() => void runJobAction(job, "dismiss")}>{busy === key + "dismiss" ? "Dismissing..." : "Dismiss reply"}</button>}
                      </div>
                    </li>
                  );
                })}
              </ul>
            )}
            {result?.message && <p className="muted" role="status">{result.message}</p>}
          </div>
        </>
      )}
    </section>
  );
}
