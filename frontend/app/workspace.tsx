"use client";

import { useState } from "react";
import Icon, { type IconName } from "./icons";
import { InvoiceDetail, StatusBadge, Timeline } from "./invoice-detail";
import { money, statuses, timeLabel } from "./presentation";
import type { ActivityEntry, Decision, Invoice, Status } from "./types";

const queues: { status: Status; matches: Status[]; title: string; icon: IconName }[] = [
  { status: "PAYMENT_REVIEW", matches: ["PAYMENT_REVIEW"], title: "Payment claims", icon: "card" },
  { status: "DISPUTED", matches: ["DISPUTED"], title: "Disputes", icon: "flag" },
  { status: "PROMISE_OVERDUE", matches: ["PROMISE_OVERDUE"], title: "Missed promises", icon: "clock" },
  { status: "NO_REPLY", matches: ["NO_REPLY", "NO_ACTIONABLE_REPLY"], title: "No actionable reply", icon: "mail" },
];

const views = {
  attention: { title: "Needs attention", icon: "inbox", description: "Review invoices that need a collections decision." },
  invoices: { title: "All invoices", icon: "invoice", description: "Track open balances, payment promises, and the next follow-up." },
  activity: { title: "Activity", icon: "activity", description: "See what happened to each invoice and why." },
} as const;

type View = keyof typeof views;

export interface WorkspaceProps {
  invoices?: Invoice[];
  activity?: ActivityEntry[];
  connected?: boolean;
  onDecision?: (id: string, decision: Decision) => Promise<void>;
}

function EmptyState({ icon, title, description }: { icon: IconName; title: string; description: string }) {
  return <div className="empty"><span className="empty-icon"><Icon name={icon} size={23} /></span><h3>{title}</h3><p>{description}</p></div>;
}

export default function Workspace({ invoices = [], activity = [], connected = false, onDecision }: WorkspaceProps) {
  const [view, setView] = useState<View>("attention");
  const [queue, setQueue] = useState<Status | null>(null);
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState<Status | "">("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [invoiceId, setInvoiceId] = useState<string | null>(null);

  const attention = invoices.filter((invoice) => queues.some((item) => item.matches.includes(invoice.status)));
  const activeQueue = queues.find((item) => item.status === queue);
  const filteredQueue = activeQueue ? attention.filter((invoice) => activeQueue.matches.includes(invoice.status)) : attention;
  const selection = filteredQueue.find((invoice) => invoice.id === selectedId) ?? filteredQueue[0];
  const search = query.trim().toLowerCase();
  const filteredInvoices = invoices.filter((invoice) =>
    (!status || invoice.status === status) &&
    (!search || invoice.id.toLowerCase().includes(search) || invoice.customer.toLowerCase().includes(search))
  );
  const invoiceSelection = filteredInvoices.find((invoice) => invoice.id === invoiceId);
  const activityList = [...activity].sort((left, right) => Date.parse(right.timestamp) - Date.parse(left.timestamp));
  const current = views[view];

  return (
    <div className="shell">
      <a className="skip-link" href="#workspace-content">Skip to workspace</a>
      <aside className="sidebar">
        <div className="brand">
          <span className="brand-icon"><Icon name="brand" size={23} /></span>
          <div><strong>Follow-Up Agent</strong><span>Accounts receivable</span></div>
        </div>
        <nav aria-label="Workspace" className="navigation">
          <p>Workspace</p>
          {(Object.keys(views) as View[]).map((key) => (
            <button key={key} type="button" aria-current={key === view ? "page" : undefined} onClick={() => setView(key)}>
              <Icon name={views[key].icon} size={19} />
              <span>{views[key].title}</span>
              {key === "attention" && connected && <span className="nav-count">{attention.length}</span>}
            </button>
          ))}
        </nav>
      </aside>
      <div className="main">
        <header className="topbar">
          <span>Collections workspace</span>
          <div className={connected ? "connection connected" : "connection"}><span />{connected ? "Workspace connected" : "Agent disconnected"}</div>
        </header>
        <main id="workspace-content" className="content" tabIndex={-1}>
          <div className="page-heading"><h1>{current.title}</h1><p>{current.description}</p></div>

          {view === "attention" && (
            <>
              <div className="metrics" aria-label="Filter by review reason">
                {queues.map((item) => (
                  <button type="button" className="surface metric" key={item.status} aria-pressed={queue === item.status} onClick={() => setQueue(queue === item.status ? null : item.status)}>
                    <span className={`metric-icon status-${statuses[item.status].color}`}><Icon name={item.icon} size={19} /></span>
                    <span className="metric-label">{item.title}</span>
                    <strong>{connected || invoices.length ? attention.filter((invoice) => item.matches.includes(invoice.status)).length : "—"}</strong>
                  </button>
                ))}
              </div>
              <div className="review-layout">
                <section className="surface review-queue" aria-label="Review queue">
                  <div className="section-header">
                    <div><h2>Review queue</h2><p>{connected || invoices.length ? `${filteredQueue.length} ${filteredQueue.length === 1 ? "invoice" : "invoices"}` : "Awaiting invoice data"}</p></div>
                    {queue && <button type="button" className="text-button" onClick={() => setQueue(null)}>Clear filter</button>}
                  </div>
                  {filteredQueue.length ? (
                    <ul className="queue-list">
                      {filteredQueue.map((invoice) => (
                        <li key={invoice.id}>
                          <button type="button" className="queue-item" aria-current={selection?.id === invoice.id ? "true" : undefined} onClick={() => setSelectedId(invoice.id)}>
                            <span className="queue-item-body">
                              <span className="queue-item-heading"><strong>{invoice.customer}</strong><strong className="money">{money(invoice.outstanding ?? invoice.amount)}</strong></span>
                              <span className="queue-item-meta"><span>{invoice.id}</span><StatusBadge status={invoice.status} /></span>
                            </span>
                            <Icon name="arrow" size={16} />
                          </button>
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <EmptyState icon="inbox" title={connected ? "No invoices to review" : "Review queue unavailable"} description={connected ? "Invoices that require a decision will appear here." : "The review queue will populate when the agent is connected."} />
                  )}
                </section>
                {selection ? <InvoiceDetail invoice={selection} onDecision={onDecision} /> : (
                  <section className="surface blank-detail" aria-label="Invoice details">
                    <div className="section-header"><h2>Invoice details</h2></div>
                    <EmptyState icon="panel" title="No invoice selected" description="Select a review item to see the conversation, outstanding balance, and available decisions." />
                  </section>
                )}
              </div>
            </>
          )}

          {view === "invoices" && (
            <>
              <section className="surface invoice-list" aria-label="Invoice list">
                <div className="list-toolbar">
                  <label className="search"><Icon name="search" size={18} /><input aria-label="Search invoices" placeholder="Search customer or invoice" value={query} onChange={(event) => setQuery(event.target.value)} /></label>
                  <select aria-label="Filter by status" value={status} onChange={(event) => setStatus(event.target.value as Status | "")}>
                    <option value="">All statuses</option>
                    {Object.entries(statuses).map(([key, definition]) => <option key={key} value={key}>{definition.label}</option>)}
                  </select>
                </div>
                <div className="table-scroll">
                  <table>
                    <thead><tr><th scope="col">Invoice</th><th scope="col">Customer</th><th scope="col">Outstanding</th><th scope="col">Status</th><th scope="col">Last contact</th><th scope="col">Next action</th><th scope="col">Playbook</th></tr></thead>
                    <tbody>{filteredInvoices.map((invoice) => (
                      <tr key={invoice.id}>
                        <td><button type="button" className="text-button" aria-expanded={invoiceId === invoice.id} onClick={() => setInvoiceId(invoiceId === invoice.id ? null : invoice.id)}>{invoice.id}</button></td>
                        <td>{invoice.customer}</td>
                        <td className="money">{money(invoice.outstanding ?? invoice.amount)}</td>
                        <td><StatusBadge status={invoice.status} /></td>
                        <td>{timeLabel(invoice.lastCommunication)}</td>
                        <td>{invoice.nextAction ?? "—"}</td>
                        <td>{invoice.progress === undefined ? "—" : `${invoice.progress} / 3`}</td>
                      </tr>
                    ))}</tbody>
                  </table>
                </div>
                {!filteredInvoices.length && (
                  <EmptyState icon="invoice" title={connected ? "No invoices found" : "Invoices unavailable"} description={connected ? "Try changing the search or status filter." : "Invoice records will appear when the agent is connected."} />
                )}
              </section>
              {invoiceSelection && <InvoiceDetail invoice={invoiceSelection} onClose={() => setInvoiceId(null)} onDecision={onDecision} />}
            </>
          )}

          {view === "activity" && (
            <section className="surface" aria-label="Activity log">
              <div className="section-header"><h2>Activity log</h2></div>
              {activityList.length ? <div className="activity-list"><Timeline entries={activityList} /></div> : (
                <EmptyState icon="activity" title={connected ? "No activity recorded" : "Activity unavailable"} description={connected ? "Reminders, customer replies, and review decisions will appear here." : "The activity log will populate when the agent is connected."} />
              )}
            </section>
          )}
        </main>
      </div>
    </div>
  );
}
