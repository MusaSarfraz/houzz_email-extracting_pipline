const MAX_CSV_CHARACTERS = 500_000;

function encodeBase64Utf8(value) {
  const bytes = new TextEncoder().encode(value);
  let binary = "";
  for (let offset = 0; offset < bytes.length; offset += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + 0x8000));
  }
  return btoa(binary);
}

function safeFilename(value) {
  const name = String(value ?? "page-data.csv")
    .replace(/[<>:"/\\|?*\u0000-\u001f]/g, "-")
    .replace(/[. ]+$/g, "")
    .slice(0, 100);
  return name.toLowerCase().endsWith(".csv") ? name : `${name || "page-data"}.csv`;
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message?.type !== "download-csv") return;
  if (sender.id !== chrome.runtime.id || !sender.url?.startsWith(chrome.runtime.getURL(""))) {
    sendResponse({ ok: false, error: "Download requests must come from this extension." });
    return;
  }
  if (typeof message.csv !== "string" || message.csv.length === 0
    || message.csv.length > MAX_CSV_CHARACTERS) {
    sendResponse({ ok: false, error: "The CSV is empty or exceeds the export size limit." });
    return;
  }

  const url = `data:text/csv;charset=utf-8;base64,${encodeBase64Utf8(message.csv)}`;
  chrome.downloads.download({
    url,
    filename: safeFilename(message.filename),
    saveAs: true,
  }).then((downloadId) => {
    sendResponse({ ok: true, downloadId });
  }).catch((error) => {
    sendResponse({ ok: false, error: error.message || "The browser could not start the download." });
  });
  return true;
});
