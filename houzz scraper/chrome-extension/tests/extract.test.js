import assert from "node:assert/strict";
import test from "node:test";
import { scanCurrentPage } from "../src/extract.js";

function element(tagName, text = "", children = [], href = "") {
  const node = {
    tagName: tagName.toUpperCase(),
    classList: new Set(["business-card"]),
    children,
    innerText: text,
    textContent: text,
    href,
    getClientRects: () => [1],
    closest: () => null,
    querySelectorAll(selector) {
      const descendants = [];
      const visit = (child) => {
        descendants.push(child);
        child.children.forEach(visit);
      };
      this.children.forEach(visit);
      if (selector === "*") return descendants;
      if (selector === "a[href]") {
        return descendants.filter((child) => child.tagName === "A" && child.href);
      }
      return [];
    },
  };
  return node;
}

test("scan extracts repeated visible records and keeps links in their own columns", () => {
  const cards = [
    element("article", "", [
      element("h2", "First business"),
      element("p", "Repair"),
      element("a", "Website", [], "https://example.invalid/first"),
    ]),
    element("article", "", [
      element("h2", "Second business"),
      element("a", "Website", [], "https://example.invalid/second"),
    ]),
    element("article", "", [
      element("h2", "Third business"),
      element("p", "Design"),
      element("a", "Website", [], "https://example.invalid/third"),
    ]),
  ];
  const section = element("section", "", cards);
  const body = element("body", "", [section]);
  const previousDocument = globalThis.document;
  const previousGetComputedStyle = globalThis.getComputedStyle;
  globalThis.document = {
    title: "Test directory",
    body: {
      querySelectorAll: () => body.querySelectorAll("*"),
    },
    querySelectorAll: () => [],
  };
  globalThis.getComputedStyle = () => ({ visibility: "visible", display: "block" });

  try {
    const result = scanCurrentPage();
    const candidate = result.candidates.find((entry) => entry.rows.length === 3);
    assert.ok(candidate);
    assert.deepEqual(candidate.columns, ["Text 1", "Text 2", "Text 3", "Link 1"]);
    assert.equal(candidate.rows[1]["Text 3"], "");
    assert.equal(candidate.rows[1]["Link 1"], "https://example.invalid/second");
    assert.equal(result.title, "Test directory");
  } finally {
    if (previousDocument === undefined) delete globalThis.document;
    else globalThis.document = previousDocument;
    if (previousGetComputedStyle === undefined) delete globalThis.getComputedStyle;
    else globalThis.getComputedStyle = previousGetComputedStyle;
  }
});
