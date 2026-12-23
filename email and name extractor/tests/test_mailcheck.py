"""Tests for the extra address checks and the DNS mail-server step. No network:
DNS answers are faked."""
import clean_leads
from email_extractor.mailcheck import junk_reason, mail_servers, slip_pairs


def test_junk_reasons():
    assert junk_reason("success.@cheaphosta.com") == "not a valid address"
    assert junk_reason("here@kitchencabinetmall.com").startswith("a word from the page")
    assert junk_reason("2026@pureroofingco.com").startswith("just a number")
    assert junk_reason("your.name@workmodule.com") == "placeholder address"
    assert junk_reason("a2244740211@acme.com").startswith("phone number")
    assert junk_reason("bob@gmail.com").startswith("breaks Gmail")          # too short
    assert junk_reason("play.go88-club.vip@gmail.com").startswith("breaks Gmail")
    assert junk_reason("admin1795140563152@acme.com").startswith("generated id")
    assert junk_reason("x@leads.leadrouter.com") == "automatic system address"
    for good in ("info@acme.com", "john.smith@gmail.com", "jsmith1987@yahoo.com",
                 "sales2@acme.com", "x3dprinting@acme.com"):
        assert junk_reason(good) is None, good


def test_slip_pairs():
    removed, notes = slip_pairs([
        "sunbeltcredit@sunbelt.com", "unbeltcredit@sunbelt.com",   # first letter lost
        "info@acme.com", "tinfo@acme.com",                         # stray \t
        "nettie@acme.com", "ettie@acme.com",                       # could be either
        "tmvconstructiongroup@tmv.com", "tmvconstuctiongroup@tmv.com",  # typo pair
        "jsmith22@acme.com", "jsmith23@acme.com",                  # different people
        "hello@kup.com", "mhello@kup.com",                         # role inbox: flag
        "b.wilson@jwa.com", "wb.wilson@jwa.com",                   # both plausible: flag
    ])
    assert "hello@kup.com" not in removed and "hello@kup.com" in notes
    assert "b.wilson@jwa.com" not in removed and "wb.wilson@jwa.com" in notes
    assert removed["unbeltcredit@sunbelt.com"].startswith("first letter missing")
    assert removed["tinfo@acme.com"].startswith("stray leading 't'")
    assert "info@acme.com" not in removed and "sunbeltcredit@sunbelt.com" not in removed
    assert "nettie@acme.com" in notes and "ettie@acme.com" in notes
    assert "tmvconstuctiongroup@tmv.com" in notes
    assert "jsmith22@acme.com" not in notes


def test_freemail_never_looked_up(tmp_path):
    # gmail.com is answered without DNS; nothing to look up means no network.
    assert mail_servers(["gmail.com", "yahoo.com"], tmp_path / "c.json") == {
        "gmail.com": "ok", "yahoo.com": "ok"}


def test_dns_step_in_cleaning():
    rows = [
        {"company_name": "Acme", "company_url": "https://acme.com", "email": "info@acme.com", "name": ""},
        {"company_name": "Gone", "company_url": "https://gone.com", "email": "info@gone.com", "name": ""},
        {"company_name": "Web", "company_url": "https://webonly.com", "email": "info@webonly.com", "name": ""},
        {"company_name": "Slow", "company_url": "https://slow.com", "email": "info@slow.com", "name": ""},
    ]
    answers = {"acme.com": "ok", "gone.com": "none", "webonly.com": "no-mx", "slow.com": None}
    kept, rejected = clean_leads.clean_rows(rows, check_mail_servers=True,
                                            lookup=lambda domains: answers)
    by_email = {k["email"]: k for k in kept}
    assert set(by_email) == {"info@acme.com", "info@webonly.com", "info@slow.com"}
    assert by_email["info@webonly.com"]["confidence"] == "low"
    assert "no mail-server record" in by_email["info@webonly.com"]["notes"]
    assert by_email["info@slow.com"]["confidence"] == "high"   # no answer: kept as is
    assert [r["reason"] for r in rejected] == ["domain can't receive email (no mail server)"]
