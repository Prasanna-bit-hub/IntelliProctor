"""The public privacy page, and the links to it from check-in and from every email."""

import re
from html.parser import HTMLParser

import pytest
from conftest import make_app

from intelliproctor import email_content

VOID = {"meta", "link", "img", "input", "br", "hr", "source"}


class Parents(HTMLParser):
    """Where the link to /privacy sits: the ids and tags around it."""

    def __init__(self):
        super().__init__()
        self.open, self.link, self.around = [], None, None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a" and attrs.get("href") == "/privacy":
            self.link, self.around = attrs, [x for x in self.open if x]
        if tag not in VOID:
            self.open.append(attrs.get("id") or tag)

    def handle_endtag(self, tag):
        if tag not in VOID and self.open:
            self.open.pop()


def text_of(html):
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def test_anyone_can_read_the_privacy_page(client):
    resp = client.get("/privacy")
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200 and "Set-Cookie" not in resp.headers
    text = text_of(html)
    for fact in ("biometric data", "0 seconds",
                 "Only signed-in reviewers can open them", "never read or keep the number",
                 "names of anything a browser extension added", "nothing about proctoring",
                 "they can delete your exam record"):
        assert fact in text, fact
    # The page's strict policy blocks these, so they'd silently do nothing.
    assert " style=" not in html and "<script" not in html
    assert "unsafe-inline" not in resp.headers["Content-Security-Policy"]


def test_its_numbers_are_this_servers_settings(tmp_path):
    client = make_app(tmp_path, RETENTION_DAYS=14, ID_RETENTION_DAYS=1).test_client()
    text = text_of(client.get("/privacy").get_data(as_text=True))
    assert "14 days after they were saved" in text
    assert "1 day after your result is released, or 14 days after you check in" in text
    assert "30 days" not in text and "7 days" not in text and "1 days" not in text


def test_check_in_links_to_it_from_the_first_step_only(client):
    page = Parents()
    page.feed(client.get("/").get_data(as_text=True))
    assert page.around[-3:] == ["main", "step-details", "footer"]
    # In a new tab: what they've typed stays.
    assert (page.link["target"], page.link["rel"]) == ("_blank", "noopener")


@pytest.mark.parametrize("sample", list(email_content.SAMPLES))
def test_every_email_links_to_it(tmp_path, sample):
    app = make_app(tmp_path, APP_ORIGIN="https://exams.college.example")
    with app.app_context():  # as the sender does: no request to take an address from
        _, html, text = email_content.render(*email_content.SAMPLES[sample])
        assert 'href="https://exams.college.example/privacy"' in html
        assert text.rstrip().endswith("https://exams.college.example/privacy")
        app.config["APP_ORIGIN"] = ""  # locally: no link rather than one that goes nowhere
        _, html, text = email_content.render(*email_content.SAMPLES[sample])
        assert "/privacy" not in html + text
        assert text.rstrip().endswith("on 21 December 2026.")
