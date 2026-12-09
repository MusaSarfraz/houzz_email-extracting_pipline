export function scanCurrentPage() {
  const MAX_NODES = 3000;
  const MAX_CANDIDATES = 8;
  const MAX_ROWS = 100;
  const MAX_FIELDS = 20;
  const MAX_CELL_LENGTH = 200;
  const MAX_RESULT_CHARACTERS = 200_000;
  const ignoredTags = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "SVG", "PATH", "TEMPLATE"]);
  const nodes = Array.from(document.body?.querySelectorAll("*") ?? []).slice(0, MAX_NODES);
  const candidates = [];
  let remainingCharacters = MAX_RESULT_CHARACTERS;
  let truncated = nodes.length >= MAX_NODES;

  function isVisible(element) {
    if (element.getClientRects().length === 0) return false;
    const style = getComputedStyle(element);
    return style.visibility !== "hidden" && style.display !== "none";
  }

  function cleanText(value) {
    return String(value ?? "").replace(/\s+/g, " ").trim().slice(0, MAX_CELL_LENGTH);
  }

  function addRows(label, columns, rows) {
    const boundedRows = [];
    for (const row of rows.slice(0, MAX_ROWS)) {
      const boundedRow = {};
      for (const column of columns.slice(0, MAX_FIELDS)) {
        boundedRow[column] = cleanText(row[column]);
      }
      const rowSize = JSON.stringify(boundedRow).length;
      if (rowSize > remainingCharacters) {
        truncated = true;
        break;
      }
      remainingCharacters -= rowSize;
      boundedRows.push(boundedRow);
    }
    if (rows.length > MAX_ROWS) truncated = true;
    if (boundedRows.length >= 2) {
      candidates.push({ label, columns: columns.slice(0, MAX_FIELDS), rows: boundedRows });
    }
  }

  function readTable(table, index) {
    const allRows = Array.from(table.querySelectorAll("tr"));
    if (allRows.length > MAX_ROWS + 1) truncated = true;
    const tableRows = allRows
      .filter((row) => isVisible(row))
      .slice(0, MAX_ROWS + 1);
    if (tableRows.length < 3) return;

    const cellRows = tableRows.map((row) =>
      Array.from(row.querySelectorAll(":scope > th, :scope > td"))
        .filter((cell) => isVisible(cell))
        .map((cell) => cleanText(cell.innerText || cell.textContent))
    );
    const width = Math.max(...cellRows.map((row) => row.length));
    if (width < 2 || width > MAX_FIELDS) return;

    const firstRowIsHeader = Array.from(tableRows[0].querySelectorAll(":scope > th")).length > 0;
    const columns = Array.from({ length: width }, (_, columnIndex) => {
      const name = firstRowIsHeader ? cellRows[0][columnIndex] : "";
      return name || `Column ${columnIndex + 1}`;
    });
    const dataRows = firstRowIsHeader ? cellRows.slice(1) : cellRows;
    addRows(`Table ${index + 1} (${dataRows.length} rows)`, columns,
      dataRows.map((cells) => Object.fromEntries(
        columns.map((column, columnIndex) => [column, cells[columnIndex] ?? ""])
      )));
  }

  function signature(element) {
    const classes = Array.from(element.classList)
      .filter((name) => name.length > 0 && !/\d/.test(name))
      .sort()
      .slice(0, 3)
      .join(".");
    return `${element.tagName}|${classes}`;
  }

  function readCard(element) {
    const leaves = Array.from(element.querySelectorAll("*"))
      .filter((child) => child.children.length === 0 && !ignoredTags.has(child.tagName) && isVisible(child));
    const values = [];
    const seen = new Set();
    for (const leaf of leaves) {
      const text = cleanText(leaf.innerText || leaf.textContent);
      if (text && !seen.has(text)) {
        values.push(text);
        seen.add(text);
        if (values.length >= MAX_FIELDS) break;
      }
    }

    const links = Array.from(element.querySelectorAll("a[href]"))
      .filter((link) => isVisible(link))
      .map((link) => link.href)
      .filter((href, index, all) => href && all.indexOf(href) === index)
      .slice(0, MAX_FIELDS);

    return { values, links };
  }

  function readRepeatedItems(items, label) {
    const extracted = items.slice(0, MAX_ROWS).map(readCard);
    const textWidth = Math.max(0, ...extracted.map((item) => item.values.length));
    const linkWidth = Math.max(0, ...extracted.map((item) => item.links.length));
    const textColumnCount = Math.min(textWidth, MAX_FIELDS);
    const linkColumnCount = Math.min(linkWidth, MAX_FIELDS - textColumnCount);
    const columns = [
      ...Array.from({ length: textColumnCount }, (_, index) => `Text ${index + 1}`),
      ...Array.from({ length: linkColumnCount }, (_, index) => `Link ${index + 1}`),
    ];
    if (columns.length === 0) return;
    const rows = extracted.map((item) => {
      const textCells = columns.slice(0, textColumnCount)
        .map((column, index) => [column, item.values[index] ?? ""]);
      const linkCells = columns.slice(textColumnCount)
        .map((column, index) => [column, item.links[index] ?? ""]);
      return Object.fromEntries([...textCells, ...linkCells]);
    });
    addRows(`${label} (${items.length} repeated items)`, columns, rows);
  }

  const foundTables = Array.from(document.querySelectorAll("table"));
  if (foundTables.length > MAX_CANDIDATES) truncated = true;
  const tables = foundTables.slice(0, MAX_CANDIDATES);
  tables.forEach(readTable);

  for (const parent of nodes) {
    if (candidates.length >= MAX_CANDIDATES || remainingCharacters <= 0) {
      truncated = true;
      break;
    }
    if (ignoredTags.has(parent.tagName) || parent.closest("table")) continue;
    const children = Array.from(parent.children).filter((child) =>
      !ignoredTags.has(child.tagName) && isVisible(child));
    if (children.length > MAX_ROWS) {
      truncated = true;
      continue;
    }
    if (children.length < 3) continue;

    const groups = new Map();
    for (const child of children) {
      const key = signature(child);
      const group = groups.get(key) ?? [];
      group.push(child);
      groups.set(key, group);
    }
    for (const group of groups.values()) {
      if (group.length < 3) continue;
      readRepeatedItems(group, `Repeated ${group[0].tagName.toLowerCase()} items`);
      if (candidates.length >= MAX_CANDIDATES || remainingCharacters <= 0) break;
    }
  }

  return { title: document.title, candidates, truncated };
}
