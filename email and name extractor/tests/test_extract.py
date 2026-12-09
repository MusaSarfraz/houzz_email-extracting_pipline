"""Unit tests for extraction + validation (no network required)."""
from email_extractor.extract import (
    _decode_cfemail,
    extract_from_html,
    extract_from_text,
)
from email_extractor.names import (
    clean_name,
    name_from_local,
    names_from_markup,
    pair,
)
from email_extractor.validate import is_valid_syntax, validate


def test_plain_and_mailto():
    html = """
      <p>Contact us at info@acme.com</p>
      <a href="mailto:sales@acme.com?subject=hi">Sales</a>
    """
    emails = extract_from_html(html)
    assert "info@acme.com" in emails
    assert "sales@acme.com" in emails


def test_html_entities():
    html = "<p>jane&#64;example-corp&#46;com</p>"  # &#64;=@ &#46;=.
    assert "jane@example-corp.com" in extract_from_html(html)


def test_humanized_obfuscation():
    assert "bob@acme.com" in extract_from_text("bob [at] acme [dot] com")
    assert "amy@acme.com" in extract_from_text("amy (at) acme (dot) com")


def test_cloudflare_decode():
    # Encode a real-looking address with an arbitrary XOR key, then decode.
    plain = "contact@realsite.net"
    key = 0x2a
    enc = bytes([key] + [ord(c) ^ key for c in plain]).hex()
    assert _decode_cfemail(enc) == plain
    html = f'<a class="__cf_email__" data-cfemail="{enc}">[email protected]</a>'
    assert "contact@realsite.net" in extract_from_html(html)


def test_noise_is_rejected():
    html = """
      <img src="logo@2x.png"> <script src="app@v2.js"></script>
      <p>you@example.com placeholder</p>
    """
    emails = extract_from_html(html)
    assert emails == set()  # all filtered as noise


def test_syntax_validation():
    assert is_valid_syntax("a@b.com")
    assert not is_valid_syntax("a@@b.com")
    assert not is_valid_syntax("no-at-sign.com")
    assert validate("real@python.org", check_mx=False)


# --- name extraction -------------------------------------------------------

def test_name_from_local():
    assert name_from_local("john.smith@acme.com") == "John Smith"
    assert name_from_local("jane_doe@acme.com") == "Jane Doe"
    assert name_from_local("mary-anne.jones@x.io") == "Mary Anne Jones"
    # Role mailboxes and ambiguous single-token locals yield no name.
    assert name_from_local("info@acme.com") == ""
    assert name_from_local("sales@acme.com") == ""
    assert name_from_local("jsmith@acme.com") == ""
    assert name_from_local("john@acme.com") == ""


def test_clean_name_rejects_non_names():
    assert clean_name("Jane Doe") == "Jane Doe"
    assert clean_name("Dr. Jane Doe") == "Jane Doe"          # honorific stripped
    assert clean_name("Jane Doe, Head of Sales") == "Jane Doe"  # role cut
    assert clean_name("Contact Us") == ""                    # non-name words
    assert clean_name("Welcome") == ""                       # single word
    assert clean_name("Floor 3") == ""                       # has a digit


def test_names_from_mailto_anchor():
    html = '<a href="mailto:jane@acme.com">Jane Doe</a>'
    assert names_from_markup(html).get("jane@acme.com") == "Jane Doe"


def test_names_from_nearby_heading():
    html = """
      <div class="card">
        <h3>Robert Brown</h3>
        <p>Operations Lead</p>
        <a href="mailto:rob@acme.com">Email Rob</a>
      </div>
    """
    assert names_from_markup(html).get("rob@acme.com") == "Robert Brown"


def test_names_from_jsonld_person():
    html = """
      <script type="application/ld+json">
      {"@context":"https://schema.org","@type":"Person",
       "name":"Alice Nguyen","email":"mailto:alice@acme.com"}
      </script>
    """
    assert names_from_markup(html).get("alice@acme.com") == "Alice Nguyen"


def test_proximity_does_not_leak_across_boundaries():
    # A name tied to an earlier address / sentence must not attach to a later
    # role mailbox two clauses away.
    html = "info@acme.com (Jane Doe handles billing). Questions? Email support@acme.com"
    names = names_from_markup(html)
    assert names.get("support@acme.com") in (None, "")
    # But an adjacent name in the same clause is still captured.
    assert names_from_markup("Reach Tom Baker tom@acme.com").get("tom@acme.com") == "Tom Baker"


def test_business_name_rejected():
    import clean_emails
    # The company's own words / trade words are not a person.
    assert clean_emails._looks_like_business("Revamp Roofing", "REVAMP ROOFING & CLADDING PTY LTD")
    assert clean_emails._looks_like_business("Steve Metalroofing", "All About Roofing and Guttering")
    assert clean_emails._looks_like_business("Hunter Roofing", "Hunter Roofing Services")
    # A real person at a trade company is kept.
    assert not clean_emails._looks_like_business("Jane Smith", "Revamp Roofing Pty Ltd")
    assert not clean_emails._looks_like_business("Darren Clark", "Acme Roofing")


def test_clean_global_email_dedup(tmp_path):
    """Each email lands under exactly one company (domain match wins), while a
    company may keep several emails."""
    import csv as _csv

    import clean_emails

    raw = tmp_path / "raw.csv"
    raw.write_text(
        "company_name,company_url,emails,names,email_count\n"
        'Acme,acme.com,"shared@partner.com; jane.doe@acme.com","; Jane Doe",2\n'
        'Beta,beta.io,"shared@partner.com; bob@beta.io","; Bob Smith",2\n'
        'Partner,partner.com,"shared@partner.com","Shared Desk",1\n',
        encoding="utf-8",
    )
    out = tmp_path / "clean.csv"
    clean_emails.run(str(raw), str(out))
    rows = list(_csv.DictReader(open(out, encoding="utf-8-sig")))

    # No email appears for more than one company.
    emails = [r["email"] for r in rows]
    assert len(emails) == len(set(emails))
    by_email = {r["email"]: r for r in rows}
    # shared@partner.com -> Partner (domain match beats first-seen Acme/Beta).
    assert by_email["shared@partner.com"]["company_name"] == "Partner"
    # A company still keeps several distinct emails.
    assert by_email["jane.doe@acme.com"]["company_name"] == "Acme"
    assert by_email["jane.doe@acme.com"]["name"] == "Jane Doe"
    assert by_email["bob@beta.io"]["company_name"] == "Beta"


def test_pair_prefers_context_over_local_part():
    # Anchor text (real name) must win over the local-part guess.
    html = '<a href="mailto:a.patel@acme.com">Anita Patel</a>'
    assert pair(html, ["a.patel@acme.com"]) == {"a.patel@acme.com": "Anita Patel"}
    # With no context, the local-part fallback fills in.
    assert pair("<p>x</p>", ["john.smith@acme.com"]) == {"john.smith@acme.com": "John Smith"}
    # Role mailbox stays nameless.
    assert pair("<p>x</p>", ["info@acme.com"]) == {"info@acme.com": ""}
