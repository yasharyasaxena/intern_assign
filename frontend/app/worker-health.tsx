"use client";

import { useState } from "react";
import { timeLabel } from "./presentation";
import type { AutomationHealth, FailedJob } from "./types";
import { errorLabel } from "./workspace-api";

export default function WorkerHealth({ health, error, onRefresh, onRetry }: {
  health?: AutomationHealth;
  error?: string;
  onRefresh?: () => Promise<void>;
  onRetry?: (job: FailedJob) => Promise<void>;
}) {
  const [retrying, setRetrying] = useState("");
  const [result, setResult] = useState<{ key: string; error?: string }>();

  async function retry(job: FailedJob) {
    const key = job.direction + job.id;
    setRetrying(key);
    setResult(undefined);
    try {
      await onRetry?.(job);
      setResult({ key });
    } catch (cause) {
      setResult({ key, error: errorLabel(cause) });
    } finally {
      setRetrying("");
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
            <div><dt>Worker status</dt><dd className="worker-state">{health.worker.state}</dd></div>
            <div><dt>Last heartbeat</dt><dd>{timeLabel(health.worker.lastHeartbeat)}</dd></div>
            <div><dt>Last successful run</dt><dd>{timeLabel(health.worker.lastSuccess)}</dd></div>
            <div><dt>Pending replies</dt><dd>{health.pendingReplies}</dd></div>
            <div><dt>Emails accepted</dt><dd>{health.sentEmails}</dd></div>
            <div><dt>Failed jobs</dt><dd>{health.failedInbound + health.failedOutbound}</dd></div>
          </dl>
          {health.worker.lastError && <p className="detail-section form-error">{health.worker.lastError}</p>}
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
                        {result?.key === key && result.error && <p className="form-error" role="alert">{result.error}</p>}
                      </div>
                      {job.retryable && onRetry && <button type="button" className="button" disabled={Boolean(error || retrying)} onClick={() => void retry(job)}>{retrying === key ? "Queuing..." : "Retry job"}</button>}
                    </li>
                  );
                })}
              </ul>
            )}
            {result && !result.error && <p className="muted" role="status">Job queued for retry.</p>}
          </div>
        </>
      )}
    </section>
  );
}
