"""The browser flow: login form, CSRF protection, upload form, PO page."""
import re

from .conftest import PASSWORD, sample


def csrf_of(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def sign_in(client, username: str):
    token = csrf_of(client.get("/login").text)
    return client.post("/login", data={"login": username, "password": PASSWORD, "csrf": token, "next": "/pos"},
                       follow_redirects=False)


def test_login_form_sets_a_session(client):
    r = sign_in(client, "creator1")
    assert r.status_code == 303 and r.headers["location"] == "/pos"
    assert "potrack_session" in r.headers["set-cookie"].lower() and "httponly" in r.headers["set-cookie"].lower()
    assert "My purchase orders" in client.get("/pos").text


def test_wrong_password_shows_a_friendly_message(client):
    token = csrf_of(client.get("/login").text)
    r = client.post("/login", data={"login": "creator1", "password": "x", "csrf": token})
    assert r.status_code == 401 and "Wrong username/email or password" in r.text


def test_forms_without_the_csrf_token_are_refused(client):
    sign_in(client, "creator1")
    r = client.post("/pos/new", files={"file": ("a.pdf", sample("sample_1_digital"), "application/pdf")})
    assert r.status_code == 400


def test_open_redirect_is_blocked(client):
    token = csrf_of(client.get("/login").text)
    r = client.post("/login", data={"login": "creator1", "password": PASSWORD, "csrf": token,
                                    "next": "https://evil.example.com"}, follow_redirects=False)
    assert r.headers["location"] == "/pos"


def test_upload_form_reads_the_pdf_and_highlights_the_bad_total(client):
    sign_in(client, "creator1")
    token = csrf_of(client.get("/pos/new").text)
    r = client.post("/pos/new", data={"csrf": token},
                    files={"file": ("s2.pdf", sample("sample_2_mismatch"), "application/pdf")}, follow_redirects=False)
    assert r.status_code == 303
    page = client.get(r.headers["location"]).text
    assert 'name="total" value="142500.00" inputmode="decimal" class="num bad"' in page
    assert "The lines add up to ₹1,24,500.00, but the PO total says ₹1,42,500.00" in page

    dup = client.post("/pos/new", data={"csrf": token},
                      files={"file": ("s2.pdf", sample("sample_2_mismatch"), "application/pdf")})
    assert dup.status_code == 409 and "PO-2026-003 already exists" in dup.text


def test_unknown_page_and_forbidden_po_show_friendly_pages(client, as_user):
    po = as_user("creator1").upload("sample_1_digital").json()
    sign_in(client, "creator2")
    r = client.get(f"/pos/{po['id']}")
    assert r.status_code == 403 and "have access to this purchase order" in r.text and "Traceback" not in r.text
    assert client.get("/nope").status_code == 404
