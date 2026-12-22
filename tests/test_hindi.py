"""The Hindi interface: everything is translated, and nothing that is kept or handed over is."""

import gettext
import html
import re
import uuid
from datetime import date

import pytest
from django import forms
from django.urls import reverse
from django.utils import translation
from django.utils.formats import date_format
from samples import sign_in
from test_binder import filled, outputs, ready  # noqa: F401  (fixtures)
from test_emissions import plant, today  # noqa: F401
from texts import ROOT, everything

from capture import binder, checks, eu_template, monitoring, reports, urls
from capture.countries import COUNTRIES
from capture.models import (
    ActivityRecord,
    CalculationRun,
    CarbonReading,
    EmissionsReport,
    EvidenceBinder,
    Meter,
    MonitoringPlan,
    Process,
    SourceDocument,
    SuppliedGood,
    SupplierFigures,
)
from core.models import AuditEvent
from core.tenancy import tenant
from core.words import both, say, t

pytestmark = pytest.mark.django_db

HINDI = re.compile("[\u0900-\u097f]")
CATALOGUE = ROOT / "locale/hi/LC_MESSAGES/django"
FILLED = re.compile(r"%\(\w+\)s|\{\}")


def translations() -> dict[str, str]:
    """What the app really uses: the compiled file."""
    with open(f"{CATALOGUE}.mo", "rb") as f:
        found = gettext.GNUTranslations(f)._catalog
    return {k: v for k, v in found.items() if k}


def one_by_one() -> list[tuple[str, str]]:
    """English and Hindi, plurals too."""
    text = (CATALOGUE.with_suffix(".po")).read_text()
    quoted = r'"((?:[^"\\]|\\.)*)"'
    found = []
    for entry in text.split("\n\n")[1:]:
        ids = re.findall(rf"^msgid(?:_plural)? {quoted}", entry, re.MULTILINE)
        found += zip(
            ids, re.findall(rf"^msgstr(?:\[\d\])? {quoted}", entry, re.MULTILINE), strict=True
        )
    return [(e.replace('\\"', '"'), h.replace('\\"', '"')) for e, h in found]


@pytest.fixture
def hindi():
    with translation.override("hi"):
        yield


# --- the catalogue ----------------------------------------------------------


def test_every_text_has_hindi_and_nothing_is_left_over(db):
    written, wanted = {english for english, _ in one_by_one()}, everything()
    assert wanted - written == set()
    assert written - wanted == set()


def test_the_compiled_file_is_up_to_date():
    assert set(translations().values()) == {hindi for _, hindi in one_by_one()}


def test_the_same_values_and_links_are_filled_in():
    for english, hindi in one_by_one():
        assert set(FILLED.findall(english)) == set(FILLED.findall(hindi)), english
        assert sorted(re.findall('href="[^"]*"', english)) == sorted(
            re.findall('href="[^"]*"', hindi)
        ), english
        assert english.count("%%") == hindi.count("%%"), english


# --- say and t --------------------------------------------------------------


def test_python_always_writes_english(hindi):
    said = say("%(item)s, %(process)s", item=say("Steel scrap"), process="Melting")
    assert f"{said}" == said == "Steel scrap, Melting"
    assert t(said) == "स्टील स्क्रैप, Melting"
    with translation.override("en"):
        assert t(said) == "Steel scrap, Melting"


def test_our_words_are_translated_and_a_persons_words_are_not(hindi):
    said = say(
        "%(item)s for %(process)s in %(month)s", item="Diesel", process="Diesel", month="May 2026"
    )
    assert t(said) == "डीज़ल, Diesel, मई 2026"


def test_a_label_inside_a_sentence(hindi):
    assert t(say("Steel scrap").lower()) == "स्टील स्क्रैप"
    assert t("limestone") == t("Limestone (not burnt lime)")
    assert t("Plant name") == "प्लांट का नाम"
    assert t(both([say("chromium"), say("nickel")])) == "क्रोमियम और निकल"


@pytest.mark.parametrize(
    ("english", "wanted"),
    [
        ("Made in India, so it counts as zero", "भारत में बना, इसलिए शून्य गिना जाता है"),
        ("Carbon in sponge iron", "कार्बन: स्पंज आयरन"),
        ("Ram & Co's 2026 figures, verified by TUV", "Ram & Co के 2026 के आँकड़े, TUV द्वारा सत्यापित"),
        ("January 2026 to March 2026", "जनवरी 2026 से मार्च 2026"),
        ("Something nobody translated", "Something nobody translated"),
        ("", ""),
    ],
)
def test_sentences_kept_in_english_are_recognised(hindi, english, wanted):
    assert t(english) == wanted


# --- the pages --------------------------------------------------------------


def words(page: str) -> str:
    page = re.sub(r"<script.*?</script>|<title>Smeltmark</title>", " ", page, flags=re.DOTALL)
    shown = re.findall(r'(?:aria-label|placeholder)="([^"]*)"', page)
    return html.unescape(" \n ".join([re.sub(r"<[^>]+>", " \n ", page), *shown]))


# What stays in English on a Hindi page: what someone typed, countries, the names of official texts
# and examples of what to type in English. The activity log shows what is stored, which is English.
STAYS = """
a steel | dri ltd | gidc, bhavnagar | gujarat, india | station road, bhavnagar | scrap goes in
steel comes out | induction furnace | ladle heater | t, chimney | at the main gate | stamped every year
at the main gate, left of the security cabin | weighbridge, crane scale | gas meter | legal metrology | google maps
about description | about boundary | about duties | about risks | about reviews | about corrections
about outsourced | about systems | about records | data protection board of india | t co
annex ii, point g, table | for cn | plus the | up for | india, fourth biennial update report
iron and steel | india's national inventory document of | keeps this method
"""


def english_in(page: str) -> list[str]:
    """Runs of English words, apart from what a person typed."""
    runs = re.findall(r"[A-Za-z]+(?:[ ,'’]+[A-Za-z]+)*", words(page))
    stays = STAYS + " | ".join(name for _, name in COUNTRIES).lower()
    ours = {english for english, hindi in one_by_one() if english != hindi}
    # Typed in by the sample plant, and a month in the name of India's inventory.
    ours -= {"None", "Unit", "Induction furnace", "December"}
    return [r for r in runs if r in ours or len(r.split()) > 1 and r.lower() not in stays]


def switch(client):
    answer = client.post("/language/", {"language": "hi", "next": "/documents/"})
    assert answer.status_code == 302 and answer.url == "/documents/"


def test_the_switch(client, two_orgs):
    page = client.get("/login/").content.decode()
    assert '<html lang="en">' in page and "हिंदी</button>" in page
    switch(client)
    page = client.get("/login/").content.decode()
    assert '<html lang="hi">' in page and "English</button>" in page and "लॉग इन करें" in page
    client.post("/language/", {"language": "en"})
    assert "Log in" in client.get("/login/").content.decode()


def test_it_never_leads_to_another_site(client):
    answer = client.post("/language/", {"language": "hi", "next": "https://evil.example/"})
    assert answer.url == "/"


def ids(org) -> dict[str, list]:
    """One of each thing a page can show, by the name its address uses."""
    with tenant(org.id):
        return {
            "run_id": [r.pk for r in CalculationRun.objects.all()],
            "report_id": [r.pk for r in EmissionsReport.objects.all()],
            "process_id": [r.pk for r in Process.objects.all()],
            "doc_id": [r.pk for r in SourceDocument.objects.all()],
            "entry_id": [r.pk for r in ActivityRecord.objects.all()[:12]],
            "reading_id": [r.pk for r in CarbonReading.objects.all()],
            "good_id": [r.pk for r in SuppliedGood.objects.all()],
            "figures_id": [r.pk for r in SupplierFigures.objects.all()],
            "meter_id": [r.pk for r in Meter.objects.all()],
            "year": [2026],
            "month": [1, 3],
            "item": ["output", "scrap"],
        }


NOT_PAGES = (
    "_file",
    "_download",
    "summary",
    "_reading",
    "document_page",
    "binder_index",
    "share",
    "method_new",
)


def addresses(org):
    found = ids(org)
    for pattern in urls.urlpatterns:
        if pattern.name in NOT_PAGES or pattern.name.endswith(NOT_PAGES):
            continue
        rows = [{}]
        for name in pattern.pattern.converters:
            rows = [
                row | {name: value} for row in rows for value in found.get(name, [uuid.uuid4()])
            ]
        for row in rows:
            yield reverse(pattern.name, kwargs=row)
    yield from ("/", "/privacy/")


def test_no_english_is_left_on_any_page(client, ready):  # noqa: F811
    org, user, *_ = ready
    with tenant(org.id):
        binder.make(org, user, 2026)
    sign_in(client, user, org)
    switch(client)
    left, seen = {}, 0
    for url in addresses(org):
        answer = client.get(url)
        if answer.status_code == 405:  # only takes what a form sends
            continue
        assert answer.status_code == 200, url
        seen += 1
        if url == "/":
            continue
        for text in english_in(answer.content.decode()):
            left.setdefault(text, url)
    assert not left, "\n" + "\n".join(f"{t} | {u}" for t, u in left.items())
    assert seen > 40


def test_what_is_wrong_is_said_in_hindi(client, ready):  # noqa: F811
    org, user, *_ = ready
    sign_in(client, user, org)
    switch(client)
    page = client.post(
        "/plant/processes/add/", {"name": "Melting", "cn_codes": "12"}
    ).content.decode()
    assert "12 CN कोड नहीं है" in page and "नाम की प्रक्रिया पहले से है" in page
    page = client.post("/data/add/", {"quantity": "41,20"}).content.decode()
    assert "संख्या ऐसे लिखें" in page
    page = client.post("/reports/2026/make/", follow=True).content.decode()
    assert "कुछ नहीं बदला है" in page


def test_djangos_own_messages_and_months(hindi):
    assert forms.CharField().error_messages["required"] == "यह भरना ज़रूरी है।"
    assert date_format(date(2026, 12, 5), "j F Y") == "5 दिसंबर 2026"
    assert date_format(date(2026, 3, 5), "j M Y") == "5 मार्च 2026"


def test_the_login_code_is_sent_in_hindi(client, two_orgs, mailoutbox):
    switch(client)
    client.post("/login/", {"email": "a@example.com"})
    assert HINDI.search(mailoutbox[0].subject)
    assert re.search(r"आपका लॉग इन कोड \d{6} है", mailoutbox[0].body)


# --- what is kept or handed over --------------------------------------------


def test_what_is_made_from_a_hindi_page_is_the_same(client, filled):  # noqa: F811
    """Calculate and make everything twice, once in each language, and compare what is stored."""
    org, user, *_ = filled
    kept = {}
    for language in ("en", "hi"):
        with translation.override(language):
            outputs(org, user)
        with translation.override(language), tenant(org.id):
            binder.make(org, user, 2026)
            run, report = CalculationRun.objects.first(), EmissionsReport.objects.first()
            plan, bound = MonitoringPlan.objects.first(), EvidenceBinder.objects.first()
            pages = [
                reports._html(report, f"capture/operator_{n}.html") for n in ("report", "summary")
            ]
            pages += [monitoring.html(plan), binder.html(bound)]
            now = r"\d\d?:\d\d"
            kept[language] = {
                "stored": (run.inputs, run.results, report.details, plan.details, bound.details),
                "pages": [re.sub(now, "", p) for p in pages],
                "eu file": eu_template.cells(report),
                "findings": [(f.title, f.why) for f in checks.run(2026)],
                "events": [(e.target, e.details) for e in AuditEvent.objects.all()],
                "versions": [x.version for x in (report, plan, bound)],
            }
    assert kept["hi"] == kept["en"]  # so the second time, nothing new was made
    assert not HINDI.search(str(kept))


def test_making_everything_in_hindi_first(filled):  # noqa: F811
    org, user, *_ = filled
    with translation.override("hi"):
        outputs(org, user)
    with translation.override("hi"), tenant(org.id):
        binder.make(org, user, 2026)
        report = EmissionsReport.objects.first()
        stored_ = [CalculationRun.objects.first().results, report.details]
        stored_ += [MonitoringPlan.objects.first().details, EvidenceBinder.objects.first().details]
        pages = [reports._html(report, f"capture/operator_{n}.html") for n in ("report", "summary")]
        pages.append(monitoring.html(MonitoringPlan.objects.first()))
        pages.append(binder.html(EvidenceBinder.objects.first()))
        events = [(e.target, e.details) for e in AuditEvent.objects.all()]
        assert not HINDI.search(str([stored_, pages, eu_template.cells(report), events]))
        with translation.override("en"):
            assert binder.is_current(
                EvidenceBinder.objects.first(), report, MonitoringPlan.objects.first()
            )
            assert reports.is_current(report, org)


def test_an_entry_made_from_a_hindi_page_is_logged_in_english(client, ready):  # noqa: F811
    org, user, *_ = ready
    sign_in(client, user, org)
    switch(client)
    with tenant(org.id):
        entry = ActivityRecord.objects.select_related("process").first()
    client.post(f"/data/{entry.id}/remove/")
    with tenant(org.id):
        event = AuditEvent.objects.filter(action="entry.remove").first()
    assert event and event.target == str(entry) and not HINDI.search(str(event.details))
