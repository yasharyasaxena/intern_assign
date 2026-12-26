"use client";

import { useState } from "react";
import Icon, { type IconName } from "./icons";
import { InvoiceDetail, StatusBadge, Timeline } from "./invoice-detail";
import { calendarDate, dateLabel, money, statuses, timeLabel } from "./presentation";
import type { ActivityEntry, AutomationHealth, AutomationStatus, Decision, FailedJob, Invoice, Review, Status } from "./types";
import WorkerHealth from "./worker-health";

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
  automation: { title: "Automation", icon: "clock", description: "Start the playbook or pause scheduled follow-ups." },
} as const;

type View = keyof typeof views;
type AutomationAction = "start" | "pause" | "resume";
type InvoiceSort = "invoice" | "amount_desc" | "due" | "customer";

export interface WorkspaceProps {
  invoices?: Invoice[];
  activity?: ActivityEntry[];
  reviews?: Review[];
  loading?: boolean;
  connected?: boolean;
  error?: string;
  onRetry?: () => Promise<void>;
  onDecision?: (id: string, decision: Decision) => Promise<void>;
  automation?: AutomationStatus;
  automationError?: string;
  health?: AutomationHealth;
  healthError?: string;
  onRetryJob?: (job: FailedJob) => Promise<void>;
  onDismissReply?: (job: FailedJob) => Promise<void>;
  automationPending?: AutomationAction | null;
  automationActionError?: string;
  onAutomationAction?: (action: AutomationAction) => Promise<void>;
}

function EmptyState({ icon, title, description }: { icon: IconName; title: string; description: string }) {
  return <div className="empty"><span className="empty-icon"><Icon name={icon} size={23} /></span><h3>{title}</h3><p>{description}</p></div>;
}

export default function Workspace({
  invoices = [], activity = [], reviews = [], loading = false, connected = false,
  error, onRetry, onDecision, automation, automationError, automationPending,
  automationActionError, onAutomationAction, health, healthError, onRetryJob, onDismissReply,
}: WorkspaceProps) {
  const [view, setView] = useState<View>("attention");
  const [queue, setQueue] = useState<Status | null>(null);
  const [queueSearch, setQueueSearch] = useState("");
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState<Status | "">("");
  const [customer, setCustomer] = useState("");
  const [sort, setSort] = useState<InvoiceSort>("invoice");
  const [activitySearch, setActivitySearch] = useState("");
  const [event, setEvent] = useState("");
  const [fromDate, setFromDate] = useState("");
  const [throughDate, setThroughDate] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [invoiceId, setInvoiceId] = useState<string | null>(null);

  const invoiceById = new Map(invoices.map((invoice) => [invoice.id, invoice]));
  const attention = reviews.flatMap((review) => {
    const invoice = invoiceById.get(review.invoiceId);
    return invoice ? [{ review, invoice }] : [];
  });
  const activeQueue = queues.find((item) => item.status === queue);
  const reviewQuery = queueSearch.trim().toLowerCase();
  const filteredQueue = attention.filter(({ review, invoice }) =>
    (!activeQueue || activeQueue.matches.includes(review.status)) &&
    matchesSearch(reviewQuery, invoice.customer, invoice.invoiceNumber, review.reason)
  );
  const selection = filteredQueue.find(({ review }) => review.id === selectedId) ?? filteredQueue[0];
  const search = query.trim().toLowerCase();
  const customers = [...new Set(invoices.map((invoice) => invoice.customer))].sort((left, right) => left.localeCompare(right));
  const filteredInvoices = invoices.filter((invoice) =>
    (!status || invoice.status === status) && (!customer || invoice.customer === customer) &&
    matchesSearch(search, invoice.invoiceNumber, invoice.customer)
  ).sort((left, right) => {
    const order = sort === "amount_desc" ? (right.outstanding ?? right.amount) - (left.outstanding ?? left.amount)
      : sort === "due" ? left.due.localeCompare(right.due)
      : sort === "customer" ? left.customer.localeCompare(right.customer)
      : 0;
    return order || left.invoiceNumber.localeCompare(right.invoiceNumber);
  });
  const exportFilters = new URLSearchParams({ sort });
  if (search) exportFilters.set("q", query.trim());
  if (status) exportFilters.set("status", status);
  if (customer) exportFilters.set("customer", customer);
  const invoiceSelection = filteredInvoices.find((invoice) => invoice.id === invoiceId);
  const eventTypes = [...new Set(activity.map((entry) => entry.title))].sort();
  const activityList = activity.filter((entry) => {
    const date = calendarDate(entry.timestamp);
    return (!event || entry.title === event) &&
      (!fromDate || date >= fromDate) && (!throughDate || date <= throughDate) &&
      matchesSearch(activitySearch.trim().toLowerCase(), entry.invoiceId, entry.customer ?? "", entry.title, entry.reason);
  }).sort((left, right) => Date.parse(right.timestamp) - Date.parse(left.timestamp));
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
          <div className={connected ? "connection connected" : "connection"}><span />{loading ? "Connecting…" : connected ? "Workspace connected" : "Agent disconnected"}</div>
        </header>
        <main id="workspace-content" className="content" tabIndex={-1}>
          <div className="page-heading"><h1>{current.title}</h1><p>{current.description}</p></div>
          {error && view !== "automation" && (
            <div className="connection-error" role="alert">
              <p>{error}{invoices.length > 0 && " Showing the last loaded data."}</p>
              {onRetry && <button type="button" className="button" onClick={() => void onRetry()}>Retry</button>}
            </div>
          )}

          {view === "attention" && (
            <>
              <div className="metrics" aria-label="Filter by review reason">
                {queues.map((item) => (
                  <button type="button" className="surface metric" key={item.status} aria-pressed={queue === item.status} onClick={() => setQueue(queue === item.status ? null : item.status)}>
                    <span className={`metric-icon status-${statuses[item.status].color}`}><Icon name={item.icon} size={19} /></span>
                    <span className="metric-label">{item.title}</span>
                    <strong>{connected || invoices.length ? attention.filter(({ review }) => item.matches.includes(review.status)).length : "—"}</strong>
                  </button>
                ))}
              </div>
              <div className="review-layout">
                <section className="surface review-queue" aria-label="Review queue">
                  <div className="section-header">
                    <div><h2>Review queue</h2><p>{connected || invoices.length ? `${filteredQueue.length} ${filteredQueue.length === 1 ? "review" : "reviews"}` : "Awaiting invoice data"}</p></div>
                    {queue && <button type="button" className="text-button" onClick={() => setQueue(null)}>Clear filter</button>}
                  </div>
                  <div className="list-toolbar queue-toolbar">
                    <label className="search"><Icon name="search" size={18} /><input aria-label="Search review queue" placeholder="Search reviews" value={queueSearch} onChange={(change) => setQueueSearch(change.target.value)} /></label>
                  </div>
                  {filteredQueue.length ? (
                    <ul className="queue-list">
                      {filteredQueue.map(({ review, invoice }) => (
                        <li key={review.id}>
                          <button type="button" className="queue-item" aria-current={selection?.review.id === review.id ? "true" : undefined} onClick={() => setSelectedId(review.id)}>
                            <span className="queue-item-body">
                              <span className="queue-item-heading"><strong>{invoice.customer}</strong><strong className="money">{money(invoice.outstanding ?? invoice.amount)}</strong></span>
                              <span className="queue-item-meta"><span>{invoice.invoiceNumber}</span><StatusBadge status={review.status} /></span>
                              <span className="queue-item-reason">{review.reason}</span>
                              {review.createdAt && <time className="queue-item-time" dateTime={review.createdAt}>{timeLabel(review.createdAt)}</time>}
                            </span>
                            <Icon name="arrow" size={16} />
                          </button>
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <EmptyState icon="inbox" title={loading ? "Loading the review queue" : connected ? (reviewQuery || activeQueue ? "No matching reviews" : "No invoices to review") : "Review queue unavailable"} description={connected ? (reviewQuery || activeQueue ? "Change the search or review reason to see other results." : "Invoices that require a decision will appear here.") : "The review queue will populate when the agent is connected."} />
                  )}
                </section>
                {selection ? <InvoiceDetail invoice={selection.invoice} review={selection.review} onDecision={onDecision} /> : (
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
                  <label className="search"><Icon name="search" size={18} /><input aria-label="Search invoices" placeholder="Search customer or invoice" maxLength={250} value={query} onChange={(event) => setQuery(event.target.value)} /></label>
                  <select aria-label="Filter by status" value={status} onChange={(event) => setStatus(event.target.value as Status | "")}>
                    <option value="">All statuses</option>
                    {Object.entries(statuses).map(([key, definition]) => <option key={key} value={key}>{definition.label}</option>)}
                  </select>
                  <select aria-label="Filter by customer" value={customer} onChange={(change) => setCustomer(change.target.value)}>
                    <option value="">All customers</option>
                    {customers.map((name) => <option key={name}>{name}</option>)}
                  </select>
                  <select aria-label="Sort invoices" value={sort} onChange={(change) => setSort(change.target.value as InvoiceSort)}>
                    <option value="invoice">Invoice number</option>
                    <option value="amount_desc">Outstanding, highest first</option>
                    <option value="due">Due date, earliest first</option>
                    <option value="customer">Customer name</option>
                  </select>
                  {connected && <a className="button export-link" href={`/api/v1/invoices/export?${exportFilters}`} download>Export CSV</a>}
                </div>
                <div className="table-scroll">
                  <table>
                    <thead><tr><th scope="col">Invoice</th><th scope="col">Customer</th><th scope="col">Outstanding</th><th scope="col">Status</th><th scope="col">Last contact</th><th scope="col">Next action</th><th scope="col">Playbook</th></tr></thead>
                    <tbody>{filteredInvoices.map((invoice) => (
                      <tr key={invoice.id}>
                        <td><button type="button" className="text-button" aria-expanded={invoiceId === invoice.id} onClick={() => setInvoiceId(invoiceId === invoice.id ? null : invoice.id)}>{invoice.invoiceNumber}</button></td>
                        <td>{invoice.customer}</td>
                        <td className="money">{money(invoice.outstanding ?? invoice.amount)}</td>
                        <td><StatusBadge status={invoice.status} /></td>
                        <td>{timeLabel(invoice.lastCommunication)}</td>
                        <td>
                          {invoice.status === "PROMISED" && invoice.promisedDate ? (
                            <>Promise due <time dateTime={invoice.promisedDate}>{dateLabel(invoice.promisedDate)}</time></>
                          ) : timeLabel(invoice.nextAction)}
                        </td>
                        <td>{invoice.progress === undefined ? "—" : `${invoice.progress} / 3`}</td>
                      </tr>
                    ))}</tbody>
                  </table>
                </div>
                {!filteredInvoices.length && (
                  <EmptyState icon="invoice" title={loading ? "Loading invoices" : connected ? "No invoices found" : "Invoices unavailable"} description={connected ? "Try changing the search or status filter." : "Invoice records will appear when the agent is connected."} />
                )}
              </section>
              {invoiceSelection && <InvoiceDetail invoice={invoiceSelection} onClose={() => setInvoiceId(null)} onDecision={onDecision} />}
            </>
          )}

          {view === "activity" && (
            <section className="surface" aria-label="Activity log">
              <div className="section-header"><h2>Activity log</h2></div>
              <div className="list-toolbar">
                <label className="search"><Icon name="search" size={18} /><input aria-label="Search activity" placeholder="Search activity" value={activitySearch} onChange={(change) => setActivitySearch(change.target.value)} /></label>
                <select aria-label="Filter activity by event" value={event} onChange={(change) => setEvent(change.target.value)}>
                  <option value="">All events</option>
                  {eventTypes.map((title) => <option key={title}>{title}</option>)}
                </select>
                <label className="date-filter">From <input aria-label="Activity from date" type="date" value={fromDate} max={throughDate || undefined} onChange={(change) => setFromDate(change.target.value)} /></label>
                <label className="date-filter">Through <input aria-label="Activity through date" type="date" value={throughDate} min={fromDate || undefined} onChange={(change) => setThroughDate(change.target.value)} /></label>
              </div>
              {activityList.length ? <div className="activity-list"><Timeline entries={activityList} /></div> : (
                <EmptyState icon="activity" title={loading ? "Loading activity" : connected ? (activity.length ? "No matching activity" : "No activity recorded") : "Activity unavailable"} description={connected ? (activity.length ? "Change the search or event filter to see other results." : "Reminders, customer replies, and review decisions will appear here.") : "The activity log will populate when the agent is connected."} />
              )}
            </section>
          )}

          {view === "automation" && (
            <>
              {automationError && <div className="connection-error" role="alert"><p>{automationError}</p>{onRetry && <button type="button" className="button" onClick={() => void onRetry()}>Retry</button>}</div>}
              <section className="surface" aria-label="Automation controls">
                <div className="section-header"><h2>Follow-up schedule</h2></div>
                {automation ? (
                  <>
                    <dl className="invoice-facts automation-facts">
                      <div><dt>Automation</dt><dd>{automation.paused ? "Paused" : "Running"}</dd></div>
                      <div><dt>Ready to start</dt><dd>{automation.ready}</dd></div>
                      <div><dt>Chasing</dt><dd>{automation.chasing}</dd></div>
                    </dl>
                    <div className="detail-section">
                      {!automation.configured && <p className="muted">{automation.configurationError ?? "Email delivery is not configured."}</p>}
                      {automation.recipientSource && <p className="muted">{automation.recipientSource === "test"
                        ? "Test delivery to mapped inboxes only."
                        : "Live delivery to customer email addresses from the CSV."}</p>}
                      {automation.capacityWarning && <p className="muted">{automation.capacityWarning}</p>}
                      <div className="decision-buttons">
                        {onAutomationAction && automation.ready > 0 && (
                          <button type="button" className="button primary" disabled={!automation.configured || Boolean(automationPending || automationError)} onClick={() => {
                            const target = automation.recipientSource === "test" ? "mapped test inboxes" : "customer addresses from the CSV";
                            if (window.confirm(`Queue ${automation.ready} initial reminders to ${target}?`)) {
                              void onAutomationAction("start");
                            }
                          }}>Start chasing</button>
                        )}
                        {onAutomationAction && (automation.paused ? (
                          <button type="button" className="button" disabled={!automation.configured || Boolean(automationPending || automationError)} onClick={() => void onAutomationAction("resume")}>Resume automation</button>
                        ) : (
                          <button type="button" className="button" disabled={Boolean(automationPending || automationError)} onClick={() => void onAutomationAction("pause")}>Pause automation</button>
                        ))}
                      </div>
                      {automationPending && <p role="status">Saving automation settings…</p>}
                      {automationActionError && <p className="form-error" role="alert">{automationActionError}</p>}
                    </div>
                  </>
                ) : (
                  <EmptyState icon="clock" title={automationError ? "Automation unavailable" : "Loading automation"} description="The agent reports whether it can send follow-ups." />
                )}
              </section>
              <WorkerHealth health={health} error={healthError} onRefresh={onRetry} onRetry={onRetryJob} onDismiss={onDismissReply} />
            </>
          )}
        </main>
      </div>
    </div>
  );
}

function matchesSearch(query: string, ...values: string[]) {
  return !query || values.some((value) => value.toLowerCase().includes(query));
}
