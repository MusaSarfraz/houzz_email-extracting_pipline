"""Tests for consolidate.py (merging our results with other extractors' lists)."""
import csv

import consolidate


def _csv(path, header, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return str(path)


def _read(path):
    return list(csv.DictReader(open(path, encoding="utf-8")))


def test_merge_ours_with_bare_list(tmp_path):
    ours = _csv(tmp_path / "ours_final.csv", ["company_name", "company_url", "email", "name"], [
        ["Acme Roofing", "https://acmeroofing.com", "info@acmeroofing.com", ""],
    ])
    bought = tmp_path / "bought.txt"
    bought.write_text("Item\n"
                      "info@acmeroofing.com\n"          # duplicate of ours
                      "joe@acmeroofing.com\n"           # gets Acme by domain
                      "u003ejoe@acmeroofing.com\n"      # encoded variant
                      "20joe@acmeroofing.com\n"         # stripped %20 variant
                      "user@domain.com\n"               # placeholder
                      "privacy@bigco.com\n"             # non-sales inbox
                      "mike@shaw.ca\n"               # non-US
                      "bob.builder@gmail.com\n"
                      "sales@otherco.com\n"
                      "franks.re\n", encoding="utf-8")
    out = tmp_path / "send_ready.csv"
    stats = consolidate.consolidate([ours, str(bought)], str(out), check_mail_servers=False)
    kept = {r["email"]: r for r in _read(out)}
    assert set(kept) == {"info@acmeroofing.com", "joe@acmeroofing.com",
                         "bob.builder@gmail.com", "sales@otherco.com"}
    assert kept["info@acmeroofing.com"]["sources"] == "ours_final.csv; bought.txt"
    assert kept["joe@acmeroofing.com"]["company_name"] == "Acme Roofing"
    assert kept["joe@acmeroofing.com"]["email_type"] == "company"
    assert kept["sales@otherco.com"]["email_type"] == "unverified"
    assert kept["bob.builder@gmail.com"]["email_type"] == "freemail"
    reasons = {r["email"]: r["reason"] for r in _read(tmp_path / "send_ready_rejected.csv")}
    assert reasons["user@domain.com"] == "placeholder address"
    assert reasons["privacy@bigco.com"].startswith("non-sales")
    assert reasons["mike@shaw.ca"] == "non-US email domain"
    assert stats["kept"] == 4


def test_leads_file_names_bare_emails_and_exclude(tmp_path):
    leads = _csv(tmp_path / "houzz_leads_x.csv", ["company_name", "company_url", "city"], [
        ["Delta Plumbing", "https://www.deltaplumb.com", "Mobile"],
    ])
    bought = _csv(tmp_path / "bought.csv", ["Contact Email 1", "First Name"], [
        ["tom@deltaplumb.com", "Tom"],
        ["old@sent.com", ""],
    ])
    excl = tmp_path / "already.txt"
    excl.write_text("old@sent.com\n", encoding="utf-8")
    out = tmp_path / "send_ready.csv"
    consolidate.consolidate([bought], str(out), leads=[leads], exclude=[str(excl)],
                            check_mail_servers=False)
    kept = {r["email"]: r for r in _read(out)}
    assert list(kept) == ["tom@deltaplumb.com"]
    assert kept["tom@deltaplumb.com"]["company_name"] == "Delta Plumbing"
    reasons = {r["email"]: r["reason"] for r in _read(tmp_path / "send_ready_rejected.csv")}
    assert reasons["old@sent.com"] == "on the exclude list"


def test_raw_packed_cells(tmp_path):
    raw = _csv(tmp_path / "raw.csv", ["company_name", "company_url", "emails", "names", "email_count"], [
        ["Acme", "https://acme.com", "a.smith@acme.com; info@acme.com", "Ann Smith; ", "2"],
    ])
    emails, _ = consolidate.read_file(raw)
    assert [e["email"] for e in emails] == ["a.smith@acme.com", "info@acme.com"]
    assert emails[0]["name"] == "Ann Smith"
