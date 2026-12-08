import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { expect, test } from "@playwright/test";

test("full document lifecycle: upload -> review -> correct -> approve -> search", async ({
  page,
}) => {
  const consoleErrors: string[] = [];
  const pageErrors: string[] = [];
  const failedResponses: string[] = [];

  page.on("console", (msg) => {
    if (msg.type() === "error") {
      const locUrl = msg.location().url ?? "";
      if (!locUrl.endsWith("/favicon.ico")) {
        consoleErrors.push(`${msg.text()} (${locUrl})`);
      }
    }
  });
  page.on("pageerror", (err) => {
    pageErrors.push(err.message);
  });
  page.on("response", (res) => {
    if (res.status() >= 400 && !res.url().endsWith("/favicon.ico")) {
      failedResponses.push(`${res.status()} ${res.url()}`);
    }
  });

  const runTag = `${Date.now().toString().slice(-6)}`;
  const invoiceNumber = `INV-E2E-${runTag}`;
  const supplierName = `Meridian Robotics ${runTag} Corp`;
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "docintel-e2e-pdf-"));
  const fixtureFilename = `e2e_invoice_${runTag}.pdf`;
  const fixturePath = path.join(tmpDir, fixtureFilename);
  const generatorScript = path.resolve(
    __dirname,
    "../../../eval/scripts/e2e_backend.py",
  );

  try {
    execFileSync(
      "python",
      [
        generatorScript,
        "--write-fixture",
        fixturePath,
        "--invoice-number",
        invoiceNumber,
        "--supplier-name",
        supplierName,
      ],
      { stdio: "pipe" },
    );

    // 1. Visit /upload, upload synthetic PDF with deliberate TOTAL_MISMATCH, wait for needs_review
    await page.goto("/upload");
    await expect(
      page.getByRole("heading", { name: "Upload Documents" }),
    ).toBeVisible();

    await page.locator("#document-file-input").setInputFiles(fixturePath);

    const queueRow = page.locator("section ul li", { hasText: fixtureFilename });
    await expect(queueRow).toBeVisible();
    await expect(queueRow.getByText("Needs Review")).toBeVisible({
      timeout: 30_000,
    });

    const inspectHref = await queueRow
      .getByRole("link", { name: /Inspect/i })
      .getAttribute("href");
    expect(inspectHref).toMatch(/^\/documents\/[0-9a-f-]+$/i);
    const docId = inspectHref!.split("/").pop()!;

    // 2. Visit /review-queue, verify document appears, and open /documents/[id]
    await page.goto("/review-queue");
    await expect(
      page.getByRole("heading", { name: "Review Queue" }),
    ).toBeVisible();

    const reviewItem = page.locator("li[role='option']", {
      hasText: invoiceNumber,
    });
    await expect(reviewItem).toBeVisible();
    await expect(reviewItem).toContainText(supplierName);

    await reviewItem.getByRole("link", { name: /Inspect/i }).click();
    await expect(page).toHaveURL(new RegExp(`/documents/${docId}$`));

    // 3. Verify left page viewer image renders and right form displays extracted fields + validation issues
    await expect(
      page.getByRole("heading", { name: fixtureFilename }),
    ).toBeVisible();

    const pageViewer = page.getByRole("region", {
      name: "Document page viewer",
    });
    const pageImg = pageViewer.locator("img");
    await expect(pageImg).toBeVisible();
    await expect
      .poll(async () =>
        pageImg.evaluate(
          (img: HTMLImageElement) => img.complete && img.naturalWidth > 0,
        ),
      )
      .toBe(true);

    await expect(page.getByText("TOTAL_MISMATCH")).toBeVisible();
    await expect(page.locator("#field-invoice_number")).toHaveValue(
      invoiceNumber,
    );
    await expect(page.locator("#field-supplier_name")).toHaveValue(
      supplierName,
    );
    await expect(page.locator("#field-subtotal")).toHaveValue("500.00");
    await expect(page.locator("#field-tax")).toHaveValue("50.00");
    await expect(page.locator("#field-total")).toHaveValue("599.00");

    // 4. Edit mismatched total -> 550.00, save corrections, verify History tab & resolved issues, then approve
    await page.locator("#field-total").fill("550.00");
    await page
      .locator("#correction-reason-input")
      .fill("Corrected total to subtotal + tax");
    await page.getByRole("button", { name: /Save Corrections/i }).click();

    await expect(
      page.getByText(/Saved 1 correction\(s\) and re-validated extraction\./i),
    ).toBeVisible();
    await expect(page.getByText("All validation checks passed")).toBeVisible();

    await page.getByRole("tab", { name: /History/i }).click();
    await expect(page.getByText("Corrections Audit Log (1)")).toBeVisible();
    const historyRow = page.locator("table tbody tr", {
      hasText: "Corrected total to subtotal + tax",
    });
    await expect(
      historyRow.getByRole("cell", { name: "total", exact: true }),
    ).toBeVisible();
    await expect(historyRow).toContainText("599.00");
    await expect(historyRow).toContainText("550.00");

    await page.getByRole("button", { name: /Approve Document/i }).click();
    await expect(page.getByText("Document approved by reviewer.")).toBeVisible();
    await expect(page.getByText("Approved", { exact: true }).first()).toBeVisible();

    // 5. Visit /search, search supplier keyword, test Hybrid/Semantic/Keyword toggles, verify result card & link back
    await page.goto("/search");
    await expect(
      page.getByRole("heading", { name: "Search Documents" }),
    ).toBeVisible();

    await page.locator("#search-query-input").fill(supplierName);
    const modeGroup = page.getByRole("group", { name: "Search mode" });

    await modeGroup.getByRole("button", { name: "Keyword" }).click();
    await page.getByRole("button", { name: "Search", exact: true }).click();

    const searchResultCard = page.locator("main ul li", {
      hasText: fixtureFilename,
    });
    await expect(searchResultCard).toBeVisible();
    await expect(searchResultCard).toContainText(supplierName);
    await expect(searchResultCard.locator("p")).toContainText("Meridian");

    await modeGroup.getByRole("button", { name: "Semantic" }).click();
    await expect(page.getByText(/SEMANTIC\s+mode/i)).toBeVisible();
    await expect(searchResultCard).toBeVisible();

    await modeGroup.getByRole("button", { name: "Hybrid" }).click();
    await expect(page.getByText(/HYBRID\s+mode/i)).toBeVisible();
    await expect(searchResultCard).toBeVisible();

    await searchResultCard.getByRole("link", { name: /Open/i }).click();
    await expect(page).toHaveURL(new RegExp(`/documents/${docId}(\\?page=1)?$`));
    await expect(
      page.getByRole("heading", { name: fixtureFilename }),
    ).toBeVisible();

    // 6. Zero console errors, zero uncaught page errors, and zero HTTP >= 400 errors (excluding missing favicon.ico)
    expect(consoleErrors).toEqual([]);
    expect(pageErrors).toEqual([]);
    expect(failedResponses).toEqual([]);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});
