import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, before, test } from "node:test";
import { chromium } from "playwright-core";

const baseURL = process.env.E2E_BASE_URL || "http://127.0.0.1:3000";
const disputeInvoice = process.env.E2E_DISPUTE_INVOICE;
const expectedReady = disputeInvoice ? 42 : 43;
let browser;

before(async () => {
  browser = await chromium.launch({
    executablePath: process.env.E2E_CHROMIUM_EXECUTABLE || undefined,
  });
});

after(async () => browser?.close());

async function openWorkspace(context) {
  const page = await browser.newPage({ baseURL, acceptDownloads: true });
  context.after(() => page.close());
  await page.goto("/");
  await page.getByText("Workspace connected", { exact: true }).waitFor();
  return page;
}

test("shows the connected review queue and imported activity", async (context) => {
  const page = await openWorkspace(context);
  await page.getByRole("heading", { name: "Needs attention" }).waitFor();
  if (disputeInvoice) {
    await page.getByRole("region", { name: "Review queue" })
      .getByRole("button", { name: new RegExp(disputeInvoice) }).waitFor();
  } else {
    await page.getByText("No invoices to review").waitFor();
  }

  const navigation = page.getByRole("navigation", { name: "Workspace" });
  await navigation.getByRole("button", { name: "Activity", exact: true }).click();
  const activity = page.getByRole("region", { name: "Activity log" });
  await activity.getByLabel("Search activity").fill("INV-101");
  const entries = activity.getByRole("listitem");
  await entries.getByText("Invoice imported", { exact: true }).waitFor();
  await entries.getByText("Imported from CSV", { exact: true }).waitFor();
  assert.equal(await entries.count(), 1);
});

test("searches the imported invoices and downloads the filtered CSV", async (context) => {
  const page = await openWorkspace(context);
  await page.getByRole("button", { name: "All invoices", exact: true }).click();
  const table = page.getByRole("table");
  assert.equal(await table.getByRole("row").count(), 44);

  await page.getByLabel("Search invoices").fill("INV-101");
  await table.getByText("Sharma Traders", { exact: true }).waitFor();
  await table.getByText("Ready", { exact: true }).waitFor();
  assert.equal(await table.getByRole("row").count(), 2);

  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("link", { name: "Export CSV" }).or(
      page.getByRole("button", { name: "Export CSV" }),
    ).click(),
  ]);
  assert.equal(download.suggestedFilename(), "follow-up-invoices.csv");
  const csv = await readFile(await download.path(), "utf8");
  const lines = csv.trim().split(/\r?\n/);
  assert.equal(lines.length, 2);
  assert.match(lines[1], /^INV-101,Sharma Traders,READY,/);

  await table.getByRole("button", { name: "INV-101", exact: true }).click();
  await page.getByRole("region", { name: "Invoice conversation" })
    .getByText("No emails recorded for this invoice.").waitFor();
});

test("leaves live campaign startup disabled without credentials", async (context) => {
  const page = await openWorkspace(context);
  await page.getByRole("button", { name: "Automation", exact: true }).click();
  await page.getByRole("region", { name: "Automation controls" }).waitFor();
  assert.equal(await page.getByRole("button", { name: "Start chasing", exact: true }).isDisabled(), true);
  const health = page.getByRole("region", { name: "Worker health" });
  await health.getByText("Last heartbeat").waitFor();
  await health.getByText("Reply worker status", { exact: true }).waitFor();
  await health.getByText("Oldest pending reply", { exact: true }).waitFor();

  const response = await page.request.get("/api/v1/automation/status");
  assert.equal(response.ok(), true);
  const { ready, chasing, configured } = await response.json();
  assert.deepEqual({ ready, chasing, configured }, { ready: expectedReady, chasing: 0, configured: false });
});

for (const [source, target] of [["csv", "customer addresses from the CSV"], ["test", "mapped test inboxes"]]) {
  test(`confirms ${source} recipients before starting a campaign`, async (context) => {
    const page = await browser.newPage({ baseURL });
    context.after(() => page.close());
    await page.route("**/api/v1/automation/status", route => route.fulfill({
      json: { configured: true, ready: 2, chasing: 0, paused: false, recipientSource: source },
    }));
    await page.route("**/api/v1/automation/start", route => route.abort());
    await page.goto("/");
    await page.getByRole("button", { name: "Automation", exact: true }).click();
    const dialog = page.waitForEvent("dialog");
    const click = page.getByRole("button", { name: "Start chasing" }).click();
    const prompt = await dialog;
    await prompt.dismiss();
    await click;
    assert.equal(prompt.message(), `Queue 2 initial reminders to ${target}?`);
  });
}

test("dismisses a failed reply through Automation", { skip: process.env.E2E_DISMISS_REPLY !== "1" }, async (context) => {
  const page = await openWorkspace(context);
  await page.getByRole("button", { name: "Automation", exact: true }).click();
  const failed = page.getByRole("listitem").filter({ hasText: "Test classifier failure" });
  await failed.getByText("Reminders held for INV-101").waitFor();
  page.once("dialog", (dialog) => dialog.accept());
  await failed.getByRole("button", { name: "Dismiss reply" }).click();
  await page.getByText("Failed reply dismissed.", { exact: true }).waitFor();
  await failed.waitFor({ state: "detached" });
});

test("rejects only INV-102 on a shared payment reply", { skip: process.env.E2E_SHARED_PAYMENT !== "1" }, async (context) => {
  const page = await openWorkspace(context);
  const status = await (await page.request.get("/api/v1/automation/status")).json();
  assert.equal(status.configured, false, "Use an isolated database with email disabled");
  const queue = page.getByRole("region", { name: "Review queue" });
  const first = queue.getByRole("button", { name: /INV-101/ });
  const second = queue.getByRole("button", { name: /INV-102/ });
  await first.waitFor();
  await second.click();
  await page.getByRole("button", { name: "Payment not received for INV-102", exact: true }).click();
  await second.waitFor({ state: "detached" });
  await page.getByRole("button", { name: "Confirm full payment", exact: true }).waitFor();
  const data = await (await page.request.get("/api/v1/workspace")).json();
  const invoice = (number) => data.invoices.find((row) => row.invoiceNumber === number);
  assert.equal(invoice("INV-101").status, "PAYMENT_REVIEW");
  assert.equal(invoice("INV-102").status, "CHASING");
  for (const number of ["INV-101", "INV-102"]) {
    assert.equal(invoice(number).outstanding, invoice(number).amount);
  }
});

test("resolves a seeded dispute and resumes chasing", { skip: !disputeInvoice }, async (context) => {
  const page = await openWorkspace(context);
  const response = await page.request.get("/api/v1/automation/status");
  assert.equal(response.ok(), true);
  assert.equal((await response.json()).configured, false, "Use an isolated database with email disabled");

  await page.getByRole("region", { name: "Review queue" })
    .getByRole("button", { name: new RegExp(disputeInvoice) }).click();
  const [decisionResponse] = await Promise.all([
    page.waitForResponse((result) =>
      result.request().method() === "POST" && /\/api\/v1\/reviews\/\d+\/resolve$/.test(result.url())
    ),
    page.getByRole("button", { name: "Resolve and resume", exact: true }).click(),
  ]);
  assert.equal(decisionResponse.ok(), true);
  assert.deepEqual(await decisionResponse.json(), { resolved: true });
  await page.getByText("No invoices to review").waitFor();

  const data = await (await page.request.get("/api/v1/workspace")).json();
  assert.equal(data.invoices.find((invoice) => invoice.invoiceNumber === disputeInvoice).status, "CHASING");
  assert.ok(data.activity.some((entry) =>
    entry.invoiceId === disputeInvoice && entry.title === "Review resolved"
  ));
});
