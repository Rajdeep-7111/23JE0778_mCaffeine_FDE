"""Every server-side rule from section 3 of the brief, exercised through the JSON API like curl would."""
import threading

import pytest
from sqlalchemy import text

from potrack.database import engine


def edit_body(po: dict, **changes) -> dict:
    body = {"revision": po["revision"], "po_number": po["po_number"] or "", "po_date": po["po_date"] or "",
            "vendor_name": po["vendor_name"] or "", "total": po["document_total"] or "",
            "line_items": [{k: (v or "") for k, v in line.items()} for line in po["line_items"]]}
    body.update(changes)
    return body


@pytest.fixture()
def submitted(as_user):
    """sample 1 uploaded and submitted by creator1."""
    po = as_user("creator1").upload("sample_1_digital").json()
    r = as_user("creator1").post(f"/api/pos/{po['id']}/submit")
    assert r.status_code == 200, r.text
    return r.json()


# --- 401: not signed in ---

def test_no_login_is_refused(client):
    for method, url in [("get", "/api/pos"), ("get", "/api/me"), ("post", "/api/pos/x/approve")]:
        assert getattr(client, method)(url).status_code == 401


def test_bad_token_and_wrong_password_are_refused(client):
    assert client.get("/api/pos", headers={"Authorization": "Bearer not-a-token"}).status_code == 401
    r = client.post("/api/auth/token", json={"login": "creator1", "password": "wrong"})
    assert r.status_code == 401 and "Wrong" in r.json()["error"]["message"]


def test_login_by_email_works_and_repeated_failures_are_throttled(client):
    ok = client.post("/api/auth/token", json={"login": "creator1@potrack.example.com", "password": "Test-Password-1"})
    assert ok.status_code == 200
    codes = [client.post("/api/auth/token", json={"login": "approver1", "password": "nope"}).status_code for _ in range(6)]
    assert codes[:5] == [401] * 5 and codes[5] == 429


def test_html_pages_redirect_to_login(client):
    r = client.get("/pos", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")


# --- upload, extraction, duplicates ---

def test_upload_creates_a_draft_with_everything_filled_in(as_user):
    r = as_user("creator1").upload("sample_1_digital")
    assert r.status_code == 201, r.text
    po = r.json()
    assert po["status"] == "DRAFT" and po["extraction_method"] == "text_layer"
    assert po["document_total"] == po["calculated_total"] == "254200.00" and po["totals_match"] is True
    assert len(po["line_items"]) == 5 and po["can_submit"] is True
    assert po["history"][0]["action"] == "CREATED"


def test_resent_copy_is_refused_as_a_duplicate_and_not_stored(as_user):
    as_user("creator1").upload("sample_1_digital")
    r = as_user("creator2").upload("sample_3_resent")
    assert r.status_code == 409
    message = r.json()["error"]["message"]
    assert "PO-2026-001 already exists" in message and "creator1" not in message
    assert len(as_user("creator2").get("/api/pos").json()["items"]) == 0


def test_database_unique_constraint_is_the_final_guard(as_user):
    as_user("creator1").upload("sample_1_digital")
    with pytest.raises(Exception):
        with engine.begin() as conn:
            conn.execute(text("UPDATE purchase_orders SET po_number_key = NULL"))  # allowed
            conn.execute(text(
                "INSERT INTO purchase_orders (id, po_number, po_number_key, status, created_by_id, extraction_method, revision) "
                "VALUES ('00000000000000000000000000000001', 'X', 'DUP', 'DRAFT', 1, 'none', 1), "
                "('00000000000000000000000000000002', 'X', 'DUP', 'DRAFT', 1, 'none', 1)"))


def test_not_a_pdf_and_too_big_are_refused(as_user):
    api = as_user("creator1")
    r = api.post("/api/pos", files={"file": ("x.pdf", b"hello world", "application/pdf")})
    assert r.status_code == 415
    r = api.post("/api/pos", files={"file": ("x.pdf", b"%PDF-" + b"0" * (5 * 1024 * 1024 + 10), "application/pdf")})
    assert r.status_code == 413


def test_approver_without_creator_role_cannot_upload(as_user):
    assert as_user("approver1").upload("sample_1_digital").status_code == 403


def test_garbled_pdf_without_ocr_gives_an_empty_form(as_user, monkeypatch):
    from potrack.settings import settings
    monkeypatch.setattr(settings, "ocr_enabled", False)
    po = as_user("creator1").upload("sample_4_garbled").json()
    assert po["extraction_method"] == "none" and po["po_number"] is None and po["line_items"] == []
    assert "can't be read automatically" in po["extraction_summary"]
    assert po["can_submit"] is False


# --- own-data rules (403 for other people's POs) ---

def test_creators_cannot_see_each_others_pos(as_user):
    po = as_user("creator1").upload("sample_1_digital").json()
    other = as_user("creator2")
    assert other.get(f"/api/pos/{po['id']}").status_code == 403
    assert other.put(f"/api/pos/{po['id']}", json=edit_body(po)).status_code == 403
    assert other.post(f"/api/pos/{po['id']}/submit").status_code == 403
    assert other.get(f"/api/pos/{po['id']}/pdf").status_code == 403
    assert other.get("/api/pos?view=mine").json()["items"] == []


def test_unknown_id_is_404(as_user):
    api = as_user("creator1")
    assert api.get("/api/pos/0b5c2c6e-8f0e-4a43-9a43-1b8f8c1e2d3f").status_code == 404
    assert api.get("/api/pos/not-a-uuid").status_code == 404


def test_approvers_do_not_see_drafts(as_user):
    po = as_user("creator1").upload("sample_1_digital").json()
    assert as_user("approver1").get(f"/api/pos/{po['id']}").status_code == 403
    assert as_user("approver1").get("/api/pos?view=to_decide").json()["items"] == []


def test_creator_cannot_open_approver_lists(as_user):
    assert as_user("creator1").get("/api/pos?view=to_decide").status_code == 403


# --- approve / reject rules ---

def test_only_approvers_can_decide(as_user, submitted):
    r = as_user("creator2").post(f"/api/pos/{submitted['id']}/approve")
    assert r.status_code == 403 and "Only approvers" in r.json()["error"]["message"]


def test_nobody_approves_their_own_po_even_with_both_roles(as_user):
    lead = as_user("lead1")
    po = lead.upload("sample_1_digital").json()
    assert lead.post(f"/api/pos/{po['id']}/submit").status_code == 200
    for action in ("approve", "reject"):
        r = lead.post(f"/api/pos/{po['id']}/{action}", json={"reason": "x"})
        assert r.status_code == 403 and "you raised" in r.json()["error"]["message"]
    assert all(p["id"] != po["id"] for p in lead.get("/api/pos?view=to_decide").json()["items"])
    assert as_user("approver1").post(f"/api/pos/{po['id']}/approve").json()["status"] == "APPROVED"


def test_lead_can_approve_someone_elses_po(as_user, submitted):
    r = as_user("lead1").post(f"/api/pos/{submitted['id']}/approve", json={"remark": "ok"})
    assert r.status_code == 200 and r.json()["status"] == "APPROVED"


def test_second_approve_is_refused(as_user, submitted):
    api = as_user("approver1")
    assert api.post(f"/api/pos/{submitted['id']}/approve").status_code == 200
    assert api.post(f"/api/pos/{submitted['id']}/approve").status_code == 409
    assert api.post(f"/api/pos/{submitted['id']}/reject", json={"reason": "late"}).status_code == 409


def test_reject_needs_a_reason(as_user, submitted):
    api = as_user("approver1")
    for body in (None, {"reason": ""}, {"reason": "   "}):
        r = api.post(f"/api/pos/{submitted['id']}/reject", json=body)
        assert r.status_code == 422
    assert api.get(f"/api/pos/{submitted['id']}").json()["status"] == "SUBMITTED"


def test_concurrent_approvals_only_one_wins(as_user, submitted):
    approver = as_user("approver1")
    lead = as_user("lead1")
    codes = []

    def go(api):
        codes.append(api.post(f"/api/pos/{submitted['id']}/approve").status_code)

    threads = [threading.Thread(target=go, args=(a,)) for a in (approver, lead, approver, lead)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(codes) == [200, 409, 409, 409]
    history = approver.get(f"/api/pos/{submitted['id']}/history").json()
    assert [h["action"] for h in history].count("APPROVED") == 1


# --- status flow, editing and locks ---

def test_full_reject_fix_resubmit_approve_flow_with_history(as_user):
    creator, approver = as_user("creator1"), as_user("approver1")
    po = creator.upload("sample_2_mismatch").json()
    assert po["totals_match"] is False and po["can_submit"] is False

    r = creator.post(f"/api/pos/{po['id']}/submit")
    assert r.status_code == 422 and any("add up to" in c for c in r.json()["error"]["checks"])

    po = creator.put(f"/api/pos/{po['id']}", json=edit_body(po, total="1,24,500.00")).json()
    assert po["totals_match"] is True and po["can_submit"] is True
    assert creator.post(f"/api/pos/{po['id']}/submit").json()["status"] == "SUBMITTED"

    # Locked while SUBMITTED, for the creator and the approver alike.
    assert creator.put(f"/api/pos/{po['id']}", json=edit_body(po, vendor_name="Changed")).status_code == 409
    assert approver.put(f"/api/pos/{po['id']}", json=edit_body(po, vendor_name="Changed")).status_code == 403

    r = approver.post(f"/api/pos/{po['id']}/reject", json={"reason": "Rate for MC-001 should be 115"})
    assert r.json()["status"] == "REJECTED"

    po = creator.get(f"/api/pos/{po['id']}").json()
    lines = po["line_items"]
    lines[0].update(unit_price="115", line_total="57500")
    po = creator.put(f"/api/pos/{po['id']}", json=edit_body(po, total="122000", line_items=lines)).json()
    assert po["can_submit"] is True
    assert creator.post(f"/api/pos/{po['id']}/submit").json()["status"] == "SUBMITTED"
    final = approver.post(f"/api/pos/{po['id']}/approve", json={"remark": "Looks right now"}).json()
    assert final["status"] == "APPROVED"

    actions = [(h["action"], h["by"], h["to"]) for h in final["history"]]
    assert actions == [
        ("CREATED", "creator1", "DRAFT"), ("EDITED", "creator1", "DRAFT"), ("SUBMITTED", "creator1", "SUBMITTED"),
        ("REJECTED", "approver1", "REJECTED"), ("EDITED", "creator1", "REJECTED"),
        ("RESUBMITTED", "creator1", "SUBMITTED"), ("APPROVED", "approver1", "APPROVED"),
    ]
    assert final["history"][3]["note"] == "Rate for MC-001 should be 115"
    assert all(h["at"] for h in final["history"])

    # APPROVED is final.
    assert creator.put(f"/api/pos/{po['id']}", json=edit_body(final)).status_code == 409
    assert creator.post(f"/api/pos/{po['id']}/submit").status_code == 409


def test_editing_to_an_existing_po_number_is_a_duplicate(as_user):
    creator = as_user("creator1")
    creator.upload("sample_1_digital")
    po = creator.upload("sample_2_mismatch").json()
    r = creator.put(f"/api/pos/{po['id']}", json=edit_body(po, po_number="po-2026-001"))
    assert r.status_code == 409 and "already exists" in r.json()["error"]["message"]


def test_stale_revision_is_refused(as_user):
    creator = as_user("creator1")
    po = creator.upload("sample_1_digital").json()
    assert creator.put(f"/api/pos/{po['id']}", json=edit_body(po, vendor_name="ABC Ind.")).status_code == 200
    r = creator.put(f"/api/pos/{po['id']}", json=edit_body(po, vendor_name="Someone else"))  # old revision
    assert r.status_code == 409


def test_unreadable_values_are_reported_per_field(as_user):
    creator = as_user("creator1")
    po = creator.upload("sample_1_digital").json()
    lines = po["line_items"]
    lines[1]["quantity"] = "three hundred"
    r = creator.put(f"/api/pos/{po['id']}", json=edit_body(po, po_date="32-13-2026", line_items=lines))
    assert r.status_code == 422
    assert {"po_date", "line-2-quantity"} <= set(r.json()["error"]["fields"])


def test_checks_rerun_on_submit_from_the_database(as_user):
    creator = as_user("creator1")
    po = creator.upload("sample_1_digital").json()
    lines = po["line_items"]
    lines[0]["line_total"] = "6000"  # wrong maths
    creator.put(f"/api/pos/{po['id']}", json=edit_body(po, line_items=lines))
    r = creator.post(f"/api/pos/{po['id']}/submit")
    assert r.status_code == 422


# --- history is append-only ---

def test_history_cannot_be_changed_even_in_sql(as_user, submitted):
    with pytest.raises(Exception, match="append-only"):
        with engine.begin() as conn:
            conn.execute(text("UPDATE history_events SET note = 'tampered'"))
    with pytest.raises(Exception, match="append-only"):
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM history_events"))


def test_there_is_no_api_to_change_history(as_user, submitted):
    api = as_user("approver1")
    for method in ("put", "delete", "patch"):
        r = getattr(api.client, method)(f"/api/pos/{submitted['id']}/history", headers=api.headers)
        assert r.status_code == 405


# --- storage and health ---

def test_pdf_opens_through_a_short_lived_signed_link(as_user, submitted, client):
    link = as_user("approver1").get(f"/api/pos/{submitted['id']}/pdf").json()
    assert link["expires_in"] == 300
    r = client.get(link["url"])
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    assert client.get("/files/forged-token").status_code == 403


def test_health_reports_database_state(client, monkeypatch):
    assert client.get("/health").json() == {"status": "ok", "database": "ok"}
    import potrack.main as main
    monkeypatch.setattr(main, "database_is_up", lambda: False)
    r = client.get("/health")
    assert r.status_code == 503 and r.json()["database"] == "unreachable"


def test_unexpected_errors_show_a_reference_not_a_stack_trace(client, as_user, monkeypatch):
    import potrack.workflow as workflow

    def boom(*a, **k):
        raise RuntimeError("secret internals")

    monkeypatch.setattr(workflow, "list_pos", boom)
    api = as_user("creator1")
    r = _NoRaiseClient(client).get("/api/pos", headers=api.headers)
    assert r.status_code == 500
    assert "secret internals" not in r.text and r.json()["error"]["reference"]


class _NoRaiseClient:
    def __init__(self, client):
        from fastapi.testclient import TestClient
        self.c = TestClient(client.app, raise_server_exceptions=False)

    def get(self, *a, **k):
        return self.c.get(*a, **k)
