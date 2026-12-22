# Follow-Up Agent

ProcWing builds AI agents that run supply-chain back-office work. A person steps in only when a decision is needed. This assignment is a small version of one of them: an agent that chases overdue invoices by email.

## What you're given

- `invoices.csv`: 20 customers and 43 overdue invoices. The email addresses are placeholders; replace them with test inboxes you control.
- `playbook.json`: the follow-up sequence. A reminder on day 0, a follow-up on day 3 and a final notice on day 7, counted from when chasing starts.
- `sample_replies.md`: 41 replies customers might send, to test your agent with.

## What the agent does

### 1. Sends follow-ups
For each overdue invoice, send real emails following the playbook. Make the timing adjustable, so a full cycle can run in minutes, not days.

### 2. Reads replies
Read the customers' replies and match each reply to the right customer and invoice.

### 3. Acts on each reply

| The customer… | The agent… |
|---|---|
| Promises to pay | Records the promised date and amount and stops chasing. If the date passes without payment, the invoice goes to the workspace. |
| Disputes the invoice | Records the reason, stops chasing, and sends it to the workspace. |
| Says they've paid | Stops chasing and sends it to the workspace for someone to confirm the payment. |
| Says anything else | Logs it and continues the playbook. |

### 4. Flags silence
If the playbook runs out and the customer still hasn't replied, the invoice goes to the workspace.

## The workspace

A page where a person sees what needs their attention and acts on it.

**Needs attention:** every invoice the agent has handed over, showing the customer, invoice, amount, why it's there and what the customer said. A person can act on each one:
- *Says paid:* confirm the payment was received, or mark it not received so chasing resumes.
- *Dispute:* mark it resolved so chasing resumes, or close the invoice.
- *Promise date passed* or *no reply:* resume chasing, or close with a note.

**All invoices:** every invoice and its current status, such as chasing, promised, disputed, waiting for confirmation, paid or closed.

**Activity:** everything the agent did (emails sent, replies read, status changes), each with the reason.

## Submit

A repo with a README that explains how to run it and, briefly, how it works.

## Next round

A deep dive into your submission. We'll run it together, and you'll walk us through how you built it and why.
