from datetime import date
from decimal import Decimal

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.utils import ProgrammingError
from samples import PDF, add, add_process, set_role, sign_in

from capture.countries import COUNTRIES
from capture.models import ITEMS, ActivityRecord, SourceDocument, SuppliedGood, SupplierFigures
from cbam_engine.defaults import EXEMPT, _table
from core.models import AuditEvent
from core.tenancy import tenant

pytestmark = pytest.mark.django_db

REPORT = SourceDocument.Kind.VERIFICATION_REPORT
LOG = SourceDocument.Kind.PRODUCTION_LOG
GOOD = {
    "item": "sponge_iron",
    "cn_code": "7203 10 00",
    "maker": "Example Sponge Ltd",
    "plant": "Siltara",
    "country": "IN",
}


@pytest.fixture(autouse=True)
def today(monkeypatch):
    set_today(monkeypatch, date(2026, 12, 17))


def set_today(monkeypatch, day):
    monkeypatch.setattr("capture.forms.localdate", lambda: day)
    monkeypatch.setattr("capture.supplier_views.localdate", lambda: day)


def add_good(org, **kw):
    with tenant(org.id):
        return SuppliedGood.objects.create(
            organisation=org, **(GOOD | {"cn_code": "72031000"} | kw)
        )


def add_figures(org, user, good, doc, **kw):
    values = {"year": 2026, "direct": Decimal("1.92"), "verifier": "Example Verifier"} | kw
    with tenant(org.id), transaction.atomic():
        return SupplierFigures.objects.create(
            organisation=org, good=good, document=doc, confirmed_by=user, **values
        )


def figures(good, **kw):
    """Form data for one good's figures."""
    return {
        "good": str(good.id),
        "year": "2026",
        "direct": "1.92",
        "indirect": "0.41",
        "verifier": "Example Verifier",
        "registry_id": "",
        "accredited": "on",
    } | kw


def entry(process, **kw):
    return {
        "month": "2026-10-01",
        "process": str(process.id),
        "item": "sponge_iron",
        "quantity": "50",
        "unit": "t",
        "note": "",
    } | kw


def rows(org, model):
    with tenant(org.id):
        return list(model.objects.all())


# --- tenant isolation -------------------------------------------------------


def test_tenants_cannot_see_each_others_suppliers(two_orgs):
    for org, user in zip(two_orgs[:2], two_orgs[2:], strict=True):
        add_figures(org, user, add_good(org), add(org, user, kind=REPORT))
    for table in ("suppliedgood", "supplierfigures"):
        with connection.cursor() as c:
            for org in two_orgs[:2]:
                with tenant(org.id):
                    c.execute(f"SELECT organisation_id FROM capture_{table}")
                    assert c.fetchall() == [(org.id,)]
            c.execute(f"SELECT count(*) FROM capture_{table}")  # no tenant set: fail closed
            assert c.fetchone()[0] == 0


def test_cannot_write_suppliers_into_another_tenant(two_orgs):
    a, b, ua, _ = two_orgs
    good, doc = add_good(a), add(a, ua, kind=REPORT)
    figs = {"good": good, "document": doc, "year": 2026, "direct": 1, "confirmed_by": ua}
    for model, row in ((SuppliedGood, GOOD | {"cn_code": "72031000"}), (SupplierFigures, figs)):
        with (
            tenant(a.id),
            pytest.raises(ProgrammingError, match="row-level security"),
            transaction.atomic(),
        ):
            model.objects.create(organisation=b, **row)


def test_other_tenants_suppliers_are_not_found_or_usable(client, two_orgs):
    a, b, ua, ub = two_orgs
    secret = add_good(a, maker="Secret Maker")
    doc_a, doc_b = add(a, ua, kind=REPORT), add(b, ub, kind=REPORT)
    figs = add_figures(a, ua, secret, doc_a)
    add_good(b)
    log, p = add(b, ub, content=PDF + b"2", kind=LOG), add_process(b)
    sign_in(client, ub, b)
    for path in (
        f"/suppliers/{secret.id}/",
        f"/suppliers/{secret.id}/remove/",
        f"/suppliers/figures/{figs.id}/",
        f"/suppliers/figures/{figs.id}/remove/",
        f"/documents/{doc_a.id}/figures/",
    ):
        assert client.post(path, figures(secret)).status_code == 404
    for path in ("/suppliers/", f"/documents/{doc_b.id}/", f"/documents/{log.id}/"):
        assert b"Secret Maker" not in client.get(path).content
    r = client.post(f"/documents/{doc_b.id}/figures/", figures(secret))
    assert b"Select a valid choice" in r.content
    r = client.post(f"/documents/{log.id}/entries/", entry(p, maker=f"good:{secret.id}"))
    assert b"Select a valid choice" in r.content
    assert rows(b, SupplierFigures) == rows(b, ActivityRecord) == []


# --- what the plant buys ----------------------------------------------------


def test_add_edit_and_remove_a_supplied_good(client, two_orgs):
    a, _, ua, _ = two_orgs
    sign_in(client, ua, a)
    r = client.post("/suppliers/add/", GOOD, follow=True)
    assert b"Example Sponge Ltd, Siltara, India" in r.content and b"7203 10 00" in r.content
    assert b"No report for 2026, so the EU default applies: 4.62" in r.content
    (good,) = rows(a, SuppliedGood)
    r = client.post("/suppliers/add/", GOOD | {"maker": "EXAMPLE sponge ltd"})
    assert b"already in the list" in r.content
    client.post(f"/suppliers/{good.id}/", GOOD | {"plant": "Raipur"})
    assert rows(a, SuppliedGood)[0].plant == "Raipur"
    client.post(f"/suppliers/{good.id}/remove/")
    assert rows(a, SuppliedGood) == []
    with tenant(a.id):
        edit = AuditEvent.objects.get(action="supplier.edit").details
        assert (edit["before"]["plant"], edit["after"]["plant"]) == ("Siltara", "Raipur")
        assert AuditEvent.objects.filter(action="supplier.remove").exists()


@pytest.mark.parametrize(
    ("item", "cn_code", "ok"),
    [
        ("sponge_iron", "72031000", True),
        ("pig_iron", "72011011", True),
        ("billets", "72071114", True),
        ("billets", "72181000", True),  # stainless
        ("ferro_alloys", "72021120", True),
        ("ferro_alloys", "72024110", True),
        ("ferro_alloys", "72026000", True),
        ("ferro_alloys", "72022100", False),  # ferro-silicon is outside CBAM
        ("ferro_alloys", "72023000", False),  # so is silico-manganese
        ("sponge_iron", "72071114", False),
        ("sponge_iron", "7203", False),
        ("sponge_iron", "", False),
        ("scrap", "72044910", False),
        ("other_alloys", "72022100", False),
    ],
)
def test_only_goods_that_carry_emissions_are_accepted(client, two_orgs, item, cn_code, ok):
    a, _, ua, _ = two_orgs
    sign_in(client, ua, a)
    client.post("/suppliers/add/", GOOD | {"item": item, "cn_code": cn_code})
    assert len(rows(a, SuppliedGood)) == ok


def test_a_good_in_use_cannot_be_removed_or_turned_into_another(client, two_orgs):
    a, _, ua, _ = two_orgs
    good = add_good(a)
    add_figures(a, ua, good, add(a, ua, kind=REPORT))
    sign_in(client, ua, a)
    r = client.post(f"/suppliers/{good.id}/remove/", follow=True)
    assert b"has numbers recorded" in r.content
    changed = GOOD | {"item": "pig_iron", "cn_code": "72011011"}
    assert b"can&#x27;t become something else" in (
        client.post(f"/suppliers/{good.id}/", changed).content
    )
    assert rows(a, SuppliedGood)[0].item == "sponge_iron"


# --- figures from a verification report -------------------------------------


def test_confirm_figures_from_a_report(client, two_orgs):
    a, _, ua, _ = two_orgs
    good, doc = add_good(a), add(a, ua, "report.pdf", kind=REPORT)
    sign_in(client, ua, a)
    url = f"/documents/{doc.id}/"
    page = client.get(url).content
    assert b'name="direct"' in page and b'name="quantity"' not in page
    r = client.post(f"{url}figures/", figures(good), follow=True)
    assert b"1.92 direct, 0.41 indirect" in r.content
    (row,) = rows(a, SupplierFigures)
    assert (row.good_id, row.year, row.document_id) == (good.id, 2026, doc.id)
    assert (row.direct, row.indirect, row.confirmed_by_id) == (
        Decimal("1.92"),
        Decimal("0.41"),
        ua.id,
    )
    with tenant(a.id):
        event = AuditEvent.objects.get(action="figures.add").details
    assert event["after"]["direct"] == "1.92" and event["after"]["document"] == str(doc.id)
    assert b"1.92 direct, 0.41 indirect" in client.get("/suppliers/").content
    assert b"1 number recorded" in client.get("/documents/").content
    # the next good from the same report keeps what they share
    initial = client.get(url).context["form"].initial
    assert initial == {"year": 2026, "verifier": "Example Verifier", "registry_id": ""}


@pytest.mark.parametrize(
    "bad",
    [
        {"accredited": ""},  # the law: no accredited verifier, no actual values
        {"verifier": " "},
        {"good": ""},
        {"year": "2025"},  # reporting periods start in 2026
        {"year": "2027"},
        {"direct": ""},
        {"direct": "-1"},
        {"direct": "1,92"},
        {"direct": "1920"},  # kg, not tonnes
        {"indirect": "410"},
        {"free_allocation": "387"},
    ],
)
def test_bad_figures_are_refused(client, two_orgs, bad):
    a, _, ua, _ = two_orgs
    good, doc = add_good(a), add(a, ua, kind=REPORT)
    sign_in(client, ua, a)
    r = client.post(f"/documents/{doc.id}/figures/", figures(good) | bad)
    assert r.status_code == 200 and b'class="problem"' in r.content
    assert rows(a, SupplierFigures) == []


def test_figures_need_a_report_not_just_any_document(client, two_orgs):
    a, _, ua, _ = two_orgs
    good, p = add_good(a), add_process(a)
    bill, report = add(a, ua), add(a, ua, content=PDF + b"2", kind=REPORT)
    sign_in(client, ua, a)
    assert client.post(f"/documents/{bill.id}/figures/", figures(good)).status_code == 404
    assert client.post(f"/documents/{report.id}/entries/", entry(p)).status_code == 404
    assert rows(a, SupplierFigures) == rows(a, ActivityRecord) == []


def test_one_set_of_figures_per_good_and_year(client, two_orgs):
    a, _, ua, _ = two_orgs
    good, doc = add_good(a), add(a, ua, kind=REPORT)
    add_figures(a, ua, good, doc)
    sign_in(client, ua, a)
    r = client.post(f"/documents/{doc.id}/figures/", figures(good))
    assert b"already figures for" in r.content
    with pytest.raises(IntegrityError):
        add_figures(a, ua, good, doc)
    with pytest.raises(IntegrityError):
        add_figures(a, ua, add_good(a, maker="Other"), doc, direct=Decimal(-1))


def test_edit_and_remove_figures_keep_the_old_ones_in_the_log(client, two_orgs):
    a, _, ua, _ = two_orgs
    good, v1 = add_good(a), add(a, ua, kind=REPORT)
    row = add_figures(a, ua, good, v1)
    v2 = add(a, ua, content=PDF + b"2", kind=REPORT, replaces=v1)
    sign_in(client, ua, a)
    assert b"Taken from version 1" in client.get(f"/documents/{v2.id}/").content
    assert client.get(f"/documents/{v1.id}/").context["form"] is None
    url = f"/suppliers/figures/{row.id}/"
    assert client.get(url).status_code == 200
    client.post(url, figures(good, direct="2.05", indirect="", free_allocation="0.3871"))
    (row,) = rows(a, SupplierFigures)
    assert (row.direct, row.indirect, row.document_id) == (Decimal("2.05"), None, v2.id)
    client.post(f"{url}remove/")
    assert rows(a, SupplierFigures) == []
    with tenant(a.id):
        edit = AuditEvent.objects.get(action="figures.edit").details
        removal = AuditEvent.objects.get(action="figures.remove").details
    assert (edit["before"]["direct"], edit["after"]["direct"]) == ("1.92", "2.05")
    assert removal["before"]["direct"] == "2.05"


# --- who made what was used -------------------------------------------------


def test_an_entry_says_who_made_it(client, two_orgs):
    a, _, ua, _ = two_orgs
    melting, rolling = add_process(a), add_process(a, "Rolling", "rolling_mill")
    good, log = add_good(a), add(a, ua, kind=LOG)
    sign_in(client, ua, a)
    url = f"/documents/{log.id}/entries/"
    client.post(url, entry(melting, maker=f"good:{good.id}"))
    client.post(url, entry(rolling, item="billets", maker=f"process:{melting.id}"))
    sponge, billets = sorted(rows(a, ActivityRecord), key=lambda r: r.item, reverse=True)
    assert (sponge.good_id, sponge.made_in_id) == (good.id, None)
    assert (billets.good_id, billets.made_in_id) == (None, melting.id)
    for page in (f"/documents/{log.id}/", "/data/2026/10/"):
        html = client.get(page).content
        assert b"Made by Example Sponge Ltd, Siltara" in html and b"Made in Melting" in html
        assert b"No maker given yet" not in html
    # editing shows the maker, and a process that made something can't be removed
    assert client.get(f"/data/{sponge.id}/").context["form"]["maker"].value() == f"good:{good.id}"
    client.post(f"/data/{billets.id}/remove/")
    record = entry(rolling, item="billets", maker=f"process:{melting.id}")
    client.post(url, record)
    client.post(f"/data/{sponge.id}/remove/")
    r = client.post(f"/plant/processes/{melting.id}/remove/", follow=True)
    assert b"has numbers recorded" in r.content


def test_a_maker_may_be_missing_but_is_flagged(client, two_orgs):
    a, _, ua, _ = two_orgs
    p, log = add_process(a), add(a, ua, kind=LOG)
    sign_in(client, ua, a)
    url = f"/documents/{log.id}/"
    client.post(f"{url}entries/", entry(p, item="scrap"))
    assert b"No maker given yet" not in client.get(url).content  # scrap brings no emissions
    client.post(f"{url}entries/", entry(p))
    assert b"No maker given yet" in client.get(url).content
    assert b"No maker given yet" in client.get("/data/2026/10/").content


def test_wrong_makers_are_refused(client, two_orgs):
    a, _, ua, _ = two_orgs
    p, log, good = add_process(a), add(a, ua, kind=LOG), add_good(a)
    sign_in(client, ua, a)
    url = f"/documents/{log.id}/entries/"
    r = client.post(url, entry(p, item="pig_iron", maker=f"good:{good.id}"))
    assert b"is listed under Sponge iron" in r.content
    r = client.post(url, entry(p, maker=f"process:{p.id}"))
    assert b"Choose the one that made it" in r.content
    assert rows(a, ActivityRecord) == []
    # a leftover choice on something that has no maker is dropped
    client.post(url, entry(p, item="scrap", maker=f"good:{good.id}"))
    assert rows(a, ActivityRecord)[0].good_id is None


def test_the_same_material_is_never_counted_twice(client, two_orgs):
    a, _, ua, _ = two_orgs
    p, log = add_process(a), add(a, ua, kind=LOG)
    one, two = add_good(a), add_good(a, maker="Second Sponge Ltd")
    sign_in(client, ua, a)
    url = f"/documents/{log.id}/entries/"
    client.post(url, entry(p))  # no maker given
    assert b"already has" in client.post(url, entry(p, maker=f"good:{one.id}")).content
    (row,) = rows(a, ActivityRecord)
    client.post(f"/data/{row.id}/", entry(p, maker=f"good:{one.id}"))
    client.post(url, entry(p, maker=f"good:{two.id}", quantity="30"))  # another maker is fine
    assert len(rows(a, ActivityRecord)) == 2
    for again in (f"good:{one.id}", ""):
        r = client.post(url, entry(p, maker=again))
        assert b"already has sponge iron for Melting in October 2026" in r.content
    with pytest.raises(IntegrityError), tenant(a.id), transaction.atomic():
        ActivityRecord.objects.filter(good=one).update(made_in=p)  # two makers at once


@pytest.mark.parametrize("role", ["viewer", "verifier"])
def test_read_only_roles_can_look_but_not_change_suppliers(client, two_orgs, role):
    a, _, ua, _ = two_orgs
    good, doc = add_good(a), add(a, ua, kind=REPORT)
    row = add_figures(a, ua, good, doc)
    set_role(ua, role)
    sign_in(client, ua, a)
    for page in ("/suppliers/", f"/documents/{doc.id}/"):
        r = client.get(page)
        assert b"Example Sponge Ltd" in r.content and b"1.92 direct" in r.content
        assert b'name="maker"' not in r.content and b'name="direct"' not in r.content
        assert b"Edit" not in r.content
    for path in (
        "/suppliers/add/",
        f"/suppliers/{good.id}/",
        f"/suppliers/{good.id}/remove/",
        f"/suppliers/figures/{row.id}/",
        f"/suppliers/figures/{row.id}/remove/",
        f"/documents/{doc.id}/figures/",
    ):
        assert client.post(path, figures(good)).status_code == 403
    assert len(rows(a, SuppliedGood)) == len(rows(a, SupplierFigures)) == 1


def test_the_list_shows_what_applies_in_each_year(client, two_orgs, monkeypatch):
    a, _, owner, _ = two_orgs
    sign_in(client, owner, a)
    good = add_good(a)
    doc = add(a, owner, kind=REPORT)
    add_figures(a, owner, good, doc)
    page = client.get("/suppliers/").content.decode()
    assert "1.92 direct" in page
    assert "EU default applies" not in page

    set_today(monkeypatch, date(2027, 3, 1))
    page = client.get("/suppliers/").content.decode()
    assert "1.92 direct" in page  # the 2026 report still holds for 2026
    assert "No report for 2027, so the EU default applies: 5.04" in page
    assert "No report for 2026" not in page


def test_a_good_from_an_exempt_country_shows_as_zero(client, two_orgs):
    a, _, owner, _ = two_orgs
    sign_in(client, owner, a)
    add_good(a, country="DE")
    page = client.get("/suppliers/").content.decode()
    assert "Counts as zero, because it is made in Germany" in page
    assert "EU default applies" not in page


def test_a_code_the_eu_does_not_list_is_pointed_out(client, two_orgs):
    a, _, owner, _ = two_orgs
    sign_in(client, owner, a)
    add_good(a, item="billets", cn_code="72079999")
    page = client.get("/suppliers/").content.decode()
    assert (
        "No report for 2026, and the EU lists no default for this CN code. Check the code." in page
    )


def test_every_country_with_default_values_can_be_chosen():
    origins = {origin for origin, _ in _table("eu-2026-1740")} - {"other", "unknown"}
    assert len(origins) == 52
    assert origins <= {code for code, _ in COUNTRIES}
    assert {code for code, _ in COUNTRIES} >= EXEMPT


def test_items_that_carry_emissions_match_the_law():
    """Annex I of Regulation (EU) 2023/956: chapter 72 except scrap (7204) and the ferro-alloys
    other than 7202 1, 7202 4 and 7202 6."""
    assert {key for key, i in ITEMS.items() if i.cn} == {
        "sponge_iron",
        "pig_iron",
        "ferro_alloys",
        "billets",
    }
