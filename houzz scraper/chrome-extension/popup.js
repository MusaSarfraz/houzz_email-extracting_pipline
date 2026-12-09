import { makeCsvFilename, toCsv } from "./src/csv.js";
import { scanCurrentPage } from "./src/extract.js";

const pageStatus = document.querySelector("#page-status");
const scanButton = document.querySelector("#scan-button");
const resultsSection = document.querySelector("#results");
const candidateSelect = document.querySelector("#candidate-select");
const coverageStatus = document.querySelector("#coverage-status");
const preview = document.querySelector("#preview");
const exportButton = document.querySelector("#export-button");
const errorMessage = document.querySelector("#error-message");

let currentResult = null;

function showError(message) {
  errorMessage.textContent = message;
  errorMessage.hidden = false;
}

function clearError() {
  errorMessage.textContent = "";
  errorMessage.hidden = true;
}

function selectedCandidate() {
  return currentResult?.candidates[Number(candidateSelect.value)] ?? null;
}

function renderPreview() {
  const candidate = selectedCandidate();
  preview.replaceChildren();
  exportButton.disabled = !candidate;
  if (!candidate) return;

  const head = document.createElement("thead");
  const headerRow = document.createElement("tr");
  for (const column of candidate.columns) {
    const cell = document.createElement("th");
    cell.textContent = column;
    headerRow.append(cell);
  }
  head.append(headerRow);
  preview.append(head);

  const body = document.createElement("tbody");
  for (const row of candidate.rows.slice(0, 5)) {
    const tableRow = document.createElement("tr");
    for (const column of candidate.columns) {
      const cell = document.createElement("td");
      cell.textContent = row[column] ?? "";
      tableRow.append(cell);
    }
    body.append(tableRow);
  }
  preview.append(body);
}

async function getActiveTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab?.id || !/^https?:\/\//i.test(tab.url ?? "")) {
    throw new Error("Open a normal HTTP or HTTPS page before inspecting it.");
  }
  return tab;
}

scanButton.addEventListener("click", async () => {
  clearError();
  currentResult = null;
  resultsSection.hidden = true;
  scanButton.disabled = true;
  pageStatus.textContent = "Inspecting the current page…";

  try {
    const tab = await getActiveTab();
    const [execution] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: scanCurrentPage,
    });
    currentResult = execution?.result;
    if (!currentResult || !Array.isArray(currentResult.candidates)) {
      throw new Error("The page did not return a usable result.");
    }

    if (currentResult.candidates.length === 0) {
      pageStatus.textContent = "No table or repeated list was detected on this page.";
      return;
    }

    candidateSelect.replaceChildren();
    currentResult.candidates.forEach((candidate, index) => {
      const option = document.createElement("option");
      option.value = String(index);
      option.textContent = candidate.label;
      candidateSelect.append(option);
    });
    coverageStatus.textContent = currentResult.truncated
      ? "Preview is bounded; some page content or rows may not be included."
      : "Choose a detected structure, then review the preview before exporting.";
    pageStatus.textContent = `Found ${currentResult.candidates.length} possible data group(s).`;
    resultsSection.hidden = false;
    renderPreview();
  } catch (error) {
    pageStatus.textContent = "Could not inspect this tab.";
    showError(error instanceof Error ? error.message : String(error));
  } finally {
    scanButton.disabled = false;
  }
});

candidateSelect.addEventListener("change", renderPreview);

exportButton.addEventListener("click", async () => {
  clearError();
  const candidate = selectedCandidate();
  if (!candidate) {
    showError("Choose a detected table or list first.");
    return;
  }

  exportButton.disabled = true;
  try {
    const tab = await getActiveTab();
    const csv = toCsv(candidate.columns, candidate.rows);
    const response = await chrome.runtime.sendMessage({
      type: "download-csv",
      csv,
      filename: makeCsvFilename(currentResult.title || tab.title),
    });
    if (!response?.ok) throw new Error(response?.error || "The CSV download failed.");
    pageStatus.textContent = "CSV download started. Page data stayed in this browser.";
  } catch (error) {
    showError(error instanceof Error ? error.message : String(error));
  } finally {
    exportButton.disabled = false;
  }
});
