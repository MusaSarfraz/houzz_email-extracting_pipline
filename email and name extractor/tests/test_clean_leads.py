"""Tests for the final cleaning pass (clean_leads.py). No network."""
import csv

import clean_leads


def _run(tmp_path, rows, **kw):
    src = tmp_path / "in_clean.csv"
    with open(src, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["company_name", "company_url", "email", "name"])
        w.writerows(rows)
    out = tmp_path / "in_final.csv"
    kw.setdefault("check_mail_servers", False)   # no network in tests
    clean_leads.run(str(src), str(out), **kw)
    kept = list(csv.DictReader(open(out, encoding="utf-8")))
    rej = list(csv.DictReader(open(tmp_path / "in_rejected.csv", encoding="utf-8")))
    return {r["email"]: r for r in kept}, {r["email"]: r["reason"] for r in rej}


def test_normalize_and_typos():
    assert clean_leads.normalize_email("%20bjones@acme.com") == "bjones@acme.com"
    assert clean_leads.normalize_email("u003einfo@acme.com") == "info@acme.com"
    assert clean_leads.normalize_email("bob@gmail.gmail") == "bob@gmail.com"
    assert clean_leads.normalize_email("x@vulcanpainters.com.you") == "x@vulcanpainters.com"
    assert clean_leads.normalize_email("x@shop.com.au") == "x@shop.com.au"


def test_relevance_tiers(tmp_path):
    kept, rej = _run(tmp_path, [
        ["Acme Roofing", "https://www.acmeroofing.com", "info@acmeroofing.com", ""],
        ["Acme Roofing", "https://www.acmeroofing.com", "acmeroofingllc@gmail.com", ""],
        ["Legacy Homes", "https://legacyhomesal.com", "don.gamble@legacy-homes.com", "Don Gamble"],
        ["Above Roofing", "https://aboveroofing.com", "info@capstoneroofingco.com", ""],
        ["1720 Designs", "https://www.1720designs.com", "sudtipos@sudtipos.com", ""],
    ])
    assert kept["info@acmeroofing.com"]["email_type"] == "company"
    assert kept["acmeroofingllc@gmail.com"]["confidence"] == "high"
    assert kept["don.gamble@legacy-homes.com"]["email_type"] == "brand"
    assert rej["info@capstoneroofingco.com"] == "third-party domain"   # trade word only
    assert rej["sudtipos@sudtipos.com"] == "third-party domain"


def test_junk_addresses(tmp_path):
    kept, rej = _run(tmp_path, [
        ["A", "https://a-co.com", "john@company.com", ""],
        ["A", "https://a-co.com", "filler@godaddy.com", ""],
        ["A", "https://a-co.com", "noreply@a-co.com", ""],
        ["A", "https://a-co.com", "collection@u.s.news", ""],
        ["A", "https://a-co.com", "done@home.here", ""],
    ])
    assert not kept
    assert rej["john@company.com"] == "placeholder address"
    assert rej["noreply@a-co.com"] == "placeholder address"
    assert rej["collection@u.s.news"] == "fake/unusual TLD"


def test_news_site_dropped_but_staff_list_kept(tmp_path):
    rows = [["Ruben B Dennis", "https://abqjournal.com", f"r{i}@abqjournal.com", ""] for i in range(20)]
    rows += [["Trinity Contractors, Inc.", "https://trin.com", f"s{i}@trin.com", ""] for i in range(20)]
    kept, rej = _run(tmp_path, rows)
    assert rej["r0@abqjournal.com"].startswith("news/directory")
    assert "s0@trin.com" in kept


def test_foreign_and_spam(tmp_path):
    rows = [
        ["Edinburgh cleaners", "https://easycartcleaning.co.uk", "care@easycartcleaning.co.uk", ""],
        ["fabet79", "https://fabet79.vip", "vf555vnco@gmail.com", ""],
        ["A Better Closet", "https://abettercloset.net", "info@abettercloset.net", ""],
    ]
    kept, rej = _run(tmp_path, rows)
    assert rej["care@easycartcleaning.co.uk"] == "non-US company site"
    assert rej["vf555vnco@gmail.com"].startswith("spam")
    assert "info@abettercloset.net" in kept
    kept, _ = _run(tmp_path, rows, allow_foreign=True)
    assert "care@easycartcleaning.co.uk" in kept


def test_names():
    assert clean_leads.clean_name("Calcval Sandy Carlson", "X") == "Sandy Carlson"
    assert clean_leads.clean_name("Sandy Hcrcabinets", "HCR Cabinets") == ""
    assert clean_leads.clean_name("Will Hightower", "Tower Homes") == "Will Hightower"
    assert clean_leads.clean_name("Hoover Alabama", "X") == ""
    assert clean_leads.clean_name("Cherry Dmh", "X") == ""


def test_max_per_company(tmp_path):
    rows = [["Acme", "https://acme.com", f"p{i}@acme.com", ""] for i in range(5)]
    rows.append(["Acme", "https://acme.com", "jo.smith@acme.com", "Jo Smith"])
    kept, rej = _run(tmp_path, rows, max_per_company=2)
    assert len(kept) == 2 and "jo.smith@acme.com" in kept
