"""Social media profiles found in the pages the email finder downloads."""
import csv
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import batch_extract  # noqa: E402
import clean_emails  # noqa: E402
import clean_leads  # noqa: E402
from email_extractor.socials import (  # noqa: E402
    SOCIAL_FIELDS, extract_socials, normalize, pick_socials,
)


@pytest.mark.parametrize("url, expected", [
    ("https://www.facebook.com/AcmeRoofing/", "https://www.facebook.com/AcmeRoofing"),
    ("https://m.facebook.com/AcmeRoofing?ref=bookmarks", "https://www.facebook.com/AcmeRoofing"),
    ("https://www.facebook.com/AcmeRoofing/reviews", "https://www.facebook.com/AcmeRoofing"),
    ("https://fb.me/AcmeRoofing", "https://www.facebook.com/AcmeRoofing"),
    ("https://www.facebook.com/profile.php?id=100063", "https://www.facebook.com/profile.php?id=100063"),
    ("https://www.facebook.com/pages/Acme-Roofing/123456789",
     "https://www.facebook.com/pages/Acme-Roofing/123456789"),
    ("https://www.instagram.com/acme_roofing/", "https://www.instagram.com/acme_roofing"),
    ("https://www.linkedin.com/company/acme-roofing/about/", "https://www.linkedin.com/company/acme-roofing"),
    ("https://www.linkedin.com/in/john-smith-123", "https://www.linkedin.com/in/john-smith-123"),
    ("https://twitter.com/AcmeRoofing", "https://x.com/AcmeRoofing"),
    ("https://twitter.com/intent/follow?screen_name=AcmeRoof", "https://x.com/AcmeRoof"),
    ("https://www.youtube.com/@AcmeRoofing/videos", "https://www.youtube.com/@AcmeRoofing"),
    ("https://www.youtube.com/channel/UC1234567890abcdefghijkl",
     "https://www.youtube.com/channel/UC1234567890abcdefghijkl"),
    ("https://www.youtube.com/user/acmeroofing", "https://www.youtube.com/user/acmeroofing"),
    ("https://www.tiktok.com/@AcmeRoofing", "https://www.tiktok.com/@acmeroofing"),
])
def test_profile_links_are_kept(url, expected):
    assert normalize(url)[1] == expected


@pytest.mark.parametrize("url", [
    # share buttons
    "https://www.facebook.com/sharer/sharer.php?u=https://acme.com",
    "https://www.linkedin.com/shareArticle?mini=true&url=x",
    "https://www.linkedin.com/sharing/share-offsite/?url=x",
    "https://twitter.com/intent/tweet?text=x",
    "https://twitter.com/share?url=x",
    # posts and videos
    "https://www.facebook.com/AcmeRoofing/posts/12345",
    "https://www.facebook.com/AcmeRoofing/videos/987",
    "https://www.instagram.com/p/Cxyz/",
    "https://www.instagram.com/reel/abc/",
    "https://x.com/AcmeRoofing/status/123",
    "https://www.youtube.com/watch?v=abc",
    "https://www.youtube.com/embed/abc",
    "https://youtu.be/abc",
    "https://www.tiktok.com/@acmeroofing/video/123",
    "https://www.linkedin.com/feed/update/urn:li:activity:1",
    # login, privacy, tracking
    "https://www.facebook.com/login.php",
    "https://facebook.com/policies/cookies",
    "https://www.facebook.com/tr?id=123&ev=PageView",
    "https://www.instagram.com/accounts/login/",
    "https://developers.facebook.com/docs",
    # builder and theme accounts
    "https://www.facebook.com/wix",
    "https://www.instagram.com/squarespace",
    "https://twitter.com/godaddy",
    "https://www.facebook.com/WordPress",
    "https://www.youtube.com/@elementor",
    # not a social site at all
    "https://www.dropbox.com/s/abc",
])
def test_non_profile_links_are_skipped(url):
    assert normalize(url) is None


def test_links_inside_page_code_are_found():
    page = r'''
    <a href="https://www.facebook.com/AcmeRoofing">Facebook</a>
    <script type="application/ld+json">{"@type": "LocalBusiness",
      "sameAs": ["https:\/\/www.instagram.com\/acmeroofing\/",
                 "https://www.linkedin.com/company/acme-roofing"]}</script>
    <div data-share="https://www.facebook.com/sharer/sharer.php?u=x"></div>
    <a href="https://www.facebook.com/elementor">theme</a>
    <a href='https://twitter.com/AcmeRoofing&quot;'>t</a>
    '''
    assert extract_socials(page) == {
        "facebook": ["https://www.facebook.com/AcmeRoofing"],
        "instagram": ["https://www.instagram.com/acmeroofing"],
        "linkedin": ["https://www.linkedin.com/company/acme-roofing"],
        "twitter": ["https://x.com/AcmeRoofing"],
    }


def test_handle_matching_the_website_wins():
    pages = [{"facebook": ["https://www.facebook.com/BuilderGuy",
                           "https://www.facebook.com/AcmeRoofing"]},
             {"facebook": ["https://www.facebook.com/BuilderGuy"]},
             {"facebook": ["https://www.facebook.com/BuilderGuy"]}]
    assert pick_socials(pages, "https://acmeroofing.com")["facebook"] == \
        "https://www.facebook.com/AcmeRoofing"
    # No handle matches the site: the one linked from the most pages.
    assert pick_socials(pages, "https://zzz-homes.com")["facebook"] == \
        "https://www.facebook.com/BuilderGuy"


def test_partial_name_match_and_capitals():
    pages = [{"instagram": ["https://www.instagram.com/someone_else"]},
             {"instagram": ["https://www.instagram.com/someone_else",
                            "https://www.instagram.com/acmeroofingal"]}]
    assert pick_socials(pages, "acme-roofing.com")["instagram"] == \
        "https://www.instagram.com/acmeroofingal"
    # Same profile in different capitals counts as one, linked from 2 pages.
    pages = [{"twitter": ["https://x.com/Other"]},
             {"twitter": ["https://x.com/BigCo"]}, {"twitter": ["https://x.com/bigco"]}]
    assert pick_socials(pages, "zzz.com")["twitter"] == "https://x.com/BigCo"


def test_one_off_link_on_an_inner_page_is_dropped():
    # Real case: a plumber's "In the media" page linked an influencer's TikTok,
    # while the plumber's own accounts sat in the footer of every page.
    footer = {"facebook": ["https://www.facebook.com/benfranklinplumbingcorp"]}
    pages = [dict(footer), dict(footer),
             {**footer, "tiktok": ["https://www.tiktok.com/@loveandrenovations"]}]
    out = pick_socials(pages, "https://www.benjaminfranklinplumbing.com")
    assert out["facebook"] == "https://www.facebook.com/benfranklinplumbingcorp"
    assert out["tiktok"] == ""
    # The same link on the homepage is kept...
    pages[0] = pages[2]
    assert pick_socials(pages, "https://www.benjaminfranklinplumbing.com")["tiktok"]
    # ...and so is a small site's only link, found on its contact page.
    only = [{}, {"instagram": ["https://www.instagram.com/jdoe_builds"]}]
    assert pick_socials(only, "https://smithhomes.com")["instagram"] == \
        "https://www.instagram.com/jdoe_builds"


def test_website_that_is_a_facebook_page():
    out = pick_socials([{"instagram": ["https://www.instagram.com/facebookfan"]}],
                       "https://www.facebook.com/AcmeRoofingAL/")
    assert out["facebook"] == "https://www.facebook.com/AcmeRoofingAL"
    assert out["instagram"] == ""          # links on facebook.com are Facebook's, not the business's
    assert set(out) == set(SOCIAL_FIELDS)


def test_no_links_gives_blank_columns():
    assert pick_socials([{}, {}], "https://acme.com") == {f: "" for f in SOCIAL_FIELDS}


def test_resume_adds_social_columns_to_an_old_file(tmp_path):
    out = tmp_path / "raw.csv"
    out.write_text("company_name,company_url,emails,names,email_count\n"
                   "Acme,acme.com,a@acme.com,,1\n", encoding="utf-8")
    batch_extract._add_social_columns(str(out))
    rows = list(csv.reader(out.open(encoding="utf-8")))
    assert rows[0] == batch_extract.OUTPUT_FIELDS
    assert rows[1] == ["Acme", "acme.com", "a@acme.com", "", "1", "", "", "", "", "", ""]
    before = out.read_text(encoding="utf-8")
    batch_extract._add_social_columns(str(out))     # already has them: untouched
    assert out.read_text(encoding="utf-8") == before


def test_social_columns_reach_the_clean_and_final_files(tmp_path):
    raw = tmp_path / "raw.csv"
    with raw.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(batch_extract.OUTPUT_FIELDS)
        w.writerow(["Acme Roofing", "https://acmeroofing.com", "info@acmeroofing.com", "", 1,
                    "https://www.facebook.com/AcmeRoofing", "", "", "", "", ""])
    clean = tmp_path / "raw_clean.csv"
    clean_emails.run(str(raw), str(clean))
    rows = list(csv.DictReader(clean.open(encoding="utf-8")))
    assert list(rows[0])[:4] == ["company_name", "company_url", "email", "name"]
    assert rows[0]["facebook"] == "https://www.facebook.com/AcmeRoofing"

    final = tmp_path / "raw_final.csv"
    clean_leads.run(str(clean), str(final), check_mail_servers=False)
    rows = list(csv.DictReader(final.open(encoding="utf-8")))
    head = list(rows[0])
    assert head[:7] == ["company_name", "company_url", "email", "name", "confidence", "email_type", "notes"]
    assert head[-6:] == list(SOCIAL_FIELDS)
    assert all(c in head for c in SOCIAL_FIELDS)
    assert rows[0]["facebook"] == "https://www.facebook.com/AcmeRoofing"


def test_old_raw_files_still_clean_without_social_columns(tmp_path):
    raw = tmp_path / "raw.csv"
    raw.write_text("company_name,company_url,emails,names,email_count\n"
                   "Acme,https://acme.com,info@acme.com,,1\n", encoding="utf-8")
    clean = tmp_path / "raw_clean.csv"
    clean_emails.run(str(raw), str(clean))
    assert clean.read_text(encoding="utf-8").splitlines()[0] == "company_name,company_url,email,name"
