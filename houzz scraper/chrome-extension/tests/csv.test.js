import assert from "node:assert/strict";
import test from "node:test";
import { makeCsvFilename, protectSpreadsheetFormula, toCsv } from "../src/csv.js";

test("CSV quotes cells and doubles embedded quotes", () => {
  assert.equal(
    toCsv(["Name", "Note"], [{ Name: 'A "quoted" name', Note: "line 1\nline 2" }]),
    '"Name","Note"\r\n"A ""quoted"" name","line 1\nline 2"',
  );
});

test("CSV protects cells that spreadsheet software could interpret as formulas", () => {
  assert.equal(protectSpreadsheetFormula("=1+1"), "'=1+1");
  assert.equal(protectSpreadsheetFormula("  @SUM(A1:A2)"), "'  @SUM(A1:A2)");
  assert.equal(protectSpreadsheetFormula("ordinary text"), "ordinary text");
});

test("filename removes filesystem-reserved characters and has a CSV suffix", () => {
  assert.equal(
    makeCsvFilename('Directory: "North/West"?', new Date("2026-01-02T03:04:05.000Z")),
    "Directory- -North-West---2026-01-02T03-04-05-000Z.csv",
  );
});
