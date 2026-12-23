"use client";

import { useEffect, useState } from "react";
import { timeLabel } from "./presentation";
import type { InvoiceMessage } from "./types";
import { api, errorLabel } from "./workspace-api";

export default function Conversation({ invoiceId }: { invoiceId: string }) {
  const [messages, setMessages] = useState<InvoiceMessage[]>();
  const [error, setError] = useState("");
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    let request: AbortController | undefined;
    function load() {
      if (request || document.visibilityState === "hidden") return;
      const controller = new AbortController();
      request = controller;
      void api<{ messages: InvoiceMessage[] }>(`invoices/${encodeURIComponent(invoiceId)}/messages`, { signal: controller.signal })
        .then((result) => {
          if (controller.signal.aborted) return;
          setMessages(result.messages);
          setError("");
        })
        .catch((cause: unknown) => {
          if (!controller.signal.aborted) setError(errorLabel(cause));
        })
        .finally(() => { request = undefined; });
    }
    load();
    document.addEventListener("visibilitychange", load);
    const timer = window.setInterval(load, 5000);
    return () => {
      request?.abort();
      document.removeEventListener("visibilitychange", load);
      window.clearInterval(timer);
    };
  }, [invoiceId, refresh]);

  return (
    <section className="detail-section" aria-label="Invoice conversation">
      <h3>Invoice conversation</h3>
      {error && <p className="form-error" role="alert">{error} <button type="button" className="text-button" onClick={() => setRefresh(refresh + 1)}>Retry conversation</button></p>}
      {!error && !messages && <p className="muted" role="status">Loading conversation...</p>}
      {messages?.length === 0 && <p className="muted">No emails recorded for this invoice.</p>}
      {messages && messages.length > 0 && (
        <ol className="conversation">
          {messages.map((message) => (
            <li key={message.id}>
              <details>
                <summary>
                  <strong>{message.subject || "(No subject)"}</strong>
                  <span>{message.direction === "INBOUND" ? "Customer reply" : "Follow-up email"} · <time dateTime={message.occurredAt}>{timeLabel(message.occurredAt)}</time></span>
                </summary>
                {message.deliveryStatus && <p className="muted">{message.deliveryStatus === "SENT" ? "Accepted by email provider" : message.deliveryStatus.replaceAll("_", " ")}</p>}
                <p className="message-body">{message.body}</p>
              </details>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
