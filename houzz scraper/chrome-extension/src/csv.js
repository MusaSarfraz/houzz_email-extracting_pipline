const FORMULA_PREFIX = /^[\t\r ]*[=+\-@]/;

export function protectSpreadsheetFormula(value) {
  const text = String(value ?? "");
  return FORMULA_PREFIX.test(text) ? `'${text}` : text;
}

export function toCsv(columns, rows) {
  const records = [columns, ...rows.map((row) => columns.map((column) => row[column] ?? ""))];
  return records
    .map((record) => record.map((value) => {
      const text = protectSpreadsheetFormula(value);
      return `"${text.replaceAll('"', '""')}"`;
    }).join(","))
    .join("\r\n");
}

export function makeCsvFilename(pageTitle, date = new Date()) {
  const safeTitle = String(pageTitle || "page-data")
    .normalize("NFKC")
    .replace(/[<>:"/\\|?*\u0000-\u001f]/g, "-")
    .replace(/\s+/g, " ")
    .trim()
    .replace(/[. ]+$/g, "")
    .slice(0, 80);
  const timestamp = date.toISOString().replace(/[:.]/g, "-");
  return `${safeTitle || "page-data"}-${timestamp}.csv`;
}
