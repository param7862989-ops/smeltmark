"""The European Commission's own spreadsheet for the operator's emissions report, filled in.

The file is the Commission's "Operator's emissions report template", V1.0 of 18 December 2026. The
CBAM Registry and verifiers take this file, so its layout, formulas and protection stay as they are:
we only put values into its yellow input cells, and Excel works out the rest when it is opened. What
goes in comes from a stored report. Cell addresses below are those of V1.0; a new version of the
template needs its own file and a check of every address.

The template is (c) European Union, licensed CC BY 4.0. Our only change is the values we fill in."""

import io
import re
import unicodedata
import zipfile
from datetime import date
from decimal import Decimal
from functools import cache
from pathlib import Path
from xml.sax.saxutils import escape

from django.utils.timezone import localtime

from cbam_engine import RULESETS, allocation
from core.words import both, say

from . import reports
from .models import MonitoringPlan, Process, format_cn

VERSION = "V1.0 of 18 December 2026"
FILE = Path(__file__).parent / "data" / "eu-operator-emissions-report-v1.0.xlsx"

A = "A_InstData"
GOODS = "I_Processes&Products"
MATERIALS = "J_Precursors"
USE = "K_PrecursorAveraging"

# Built-in limits: user manual, page 6, and the number of rows in sheets B and F.
MOST = {"processes": 20, "goods": 100, "makers": 25, "streams": 75, "own": 200, "bought": 300}
ROOM = {
    "processes": say("processes"),
    "goods": say("CN codes in one process"),
    "makers": say("makers"),
    "streams": say("fuels and materials"),
    "bought": say("bought materials"),
}
PROCESS_ROWS = 172  # how far apart the 20 process blocks of sheet I are

BENCHMARKS = {
    "C": "(C) C Steel BF/BOF",
    "D": "(D) C steel DRI/EAF",
    "E": "(E) C steel scrap/EAF",
    "F": "(F) Low alloy BF/BOF",
    "G": "(G) Low alloy DRI/EAF",
    "H": "(H) Low alloy scrap/EAF",
    "J": "(J) High alloy EAF",
}
AGENTS = {"Coal": "Coal or coke", "Coke": "Coal or coke"} | {
    name: name for name in ("Natural gas", "Hydrogen")
}
PARTS = {"manganese": "AH", "chromium": "AI", "nickel": "AJ", "other_alloys": "AK", "carbon": "AL"}

ALLOYS = ("manganese", "chromium", "nickel", "other_alloys")

# India sells gas by the cubic metre at 15 C. The regulation's is at 0 C: (EU) 2025/2547, Article 2.
NORMAL_PER_STANDARD = Decimal("273.15") / Decimal("288.15")

# Where the parts of each address go: sheet A, from the operator's row and from the plant's.
ADDRESS = {"city": 0, "street": 1, "street_number": 3, "postcode": 4}
LIMITS = {"city": 35, "street": 70, "street_number": 35, "postcode": 17}


class CantFill(Exception):
    """The template can't show this report; `cannot(report)` says why."""


def cannot(report) -> list[str]:
    """Why the template can't hold this report, or would work out other figures than it."""
    c = reports.contents(report.run, report.details)
    found, makes, uses = [], {}, {}
    known = _codes()
    for p in c["processes"]:
        for g in p["goods"]:
            makes.setdefault(g["cn_code"], []).append(p["name"])
        kinds = {known[g["cn_code"]][1] for g in p["goods"] if g["cn_code"] in known}
        if len(kinds) > 1:
            found.append(
                say(
                    "%(name)s makes goods of different kinds (%(kinds)s). The EU file takes one kind for each process. Set them up as separate processes.",
                    name=p["name"],
                    kinds=", ".join(sorted(kinds)),
                )
            )
        if len({g["allocation"]["process"] for g in p["goods"]}) > 1:
            found.append(
                say(
                    "The goods made in %(name)s have different free allocation benchmarks. The EU file averages them over the process, and the report doesn't.",
                    name=p["name"],
                )
            )
        if Decimal(p["own_emissions"]) < 0:
            found.append(say("The emissions of %(name)s are below zero.", name=p["name"]))
        for line in p["precursors"]:
            uses.setdefault(_code_of(line, c), {}).setdefault(p["name"], set()).add(
                bool(line["made_in"])
            )
            if line["made_in"] and len(_process(c, line["made_in"])["goods"]) > 1:
                maker = _process(c, line["made_in"])["name"]
                found.append(
                    say(
                        "%(name)s uses steel from %(maker)s, which makes several CN codes. The EU file needs to know how much of each was used, and that isn't recorded.",
                        name=p["name"],
                        maker=maker,
                    )
                )
    found += [
        say(
            "CN %(code)s is made in %(names)s. The EU allows one process for each CN code.",
            code=format_cn(code),
            names=both(names),
        )
        for code, names in makes.items()
        if len(names) > 1
    ]
    found += [
        say(
            "CN %(code)s is both made here and bought, and %(by)s use it. The EU file averages the two over the plant, and the report doesn't.",
            code=format_cn(code),
            by=both(by),
        )
        for code, by in uses.items()
        if code and len(by) > 1 and len(set().union(*by.values())) > 1
    ]
    codes = {*makes, *(m["cn_code"] for m in _bought(c))}
    found += [
        say("CN %(code)s isn't in the EU file's list.", code=format_cn(code))
        for code in sorted(codes - set(known))
    ]
    sizes = {
        "processes": len(c["processes"]),
        "goods": max(len(p["goods"]) for p in c["processes"]),
        "makers": len(_makers(c)),
        "streams": sum(len(p["streams"]) for p in c["processes"]),
        "bought": len(_bought(c)),
    }
    found += [
        say(
            "The EU file has room for %(most)s %(what)s, and this report has %(n)s.",
            most=MOST[what],
            what=say(ROOM[what]),
            n=n,
        )
        for what, n in sizes.items()
        if n > MOST[what]
    ]
    return list(dict.fromkeys(found))


def cells(report) -> tuple[dict[str, dict[str, object]], list[tuple[str, str, str]]]:
    """What goes into which cell, by sheet, and what is left for the user: (sheet, cells, what)."""
    c = reports.contents(report.run, report.details)
    plan = _plan(report)
    sheets, left = {}, []
    a, a_left = _plant(report, plan)
    sheets[A] = a
    left += a_left
    sheets["B_EmInst"], sheets["C_Emissions&Energy"] = _streams(c)
    sheets["D_CN_selector"] = _selected(c)
    sheets["E_ProcessConstruction"] = _processes(c)
    sheets["F_ConnectInst"] = _connected(c)
    sheets[GOODS], goods_left = _goods(c, plan)
    sheets[MATERIALS], sheets[USE], materials_left = _materials(c, report)
    return sheets, left + goods_left + materials_left


def shares(report) -> list[dict]:
    """Where the EU file will show a smaller share of default values than the report. It counts a
    plant's own steel as having none (sheet J, column BW), whatever that steel was made from. The
    regulation asks for the share of all the embedded emissions: Annex IV, point 1.2(4)(b)."""
    c, found = reports.contents(report.run, report.details), []
    for p in c["processes"]:
        if not any(line["made_in"] and _rests_on_defaults(c, line) for line in p["precursors"]):
            continue
        default = sum(
            line["tonnes"] * Decimal(line["good"]["per_tonne"])
            for line in p["precursors"]
            if line["good"] and line["good"]["value"] == "default"
        )
        found.append(
            {
                "process": p["name"],
                "report": p["default_share"],
                "eu_file": default / Decimal(p["emissions"]),
            }
        )
    return found


def _rests_on_defaults(c, line) -> bool:
    return bool(Decimal(_process(c, line["made_in"])["default_share"]))


def build(report) -> bytes:
    if cannot(report):
        raise CantFill
    return fill(cells(report)[0])


# --- reading a report -------------------------------------------------------


def _process(c, pid) -> dict:
    return next(p for p in c["processes"] if p["id"] == pid)


def _code_of(line, c) -> str:
    """The CN code of a material that brings emissions with it, bought or made here."""
    if line["good"]:
        return line["good"]["cn_code"]
    goods = _process(c, line["made_in"])["goods"]
    return goods[0]["cn_code"] if len(goods) == 1 else ""


def _maker(good) -> tuple[str, str, str]:
    return good["maker"], good["plant"], good["country"]


def _makers(c) -> list[tuple[tuple, dict]]:
    """Every plant something was bought from, once."""
    found = {}
    for m in _bought(c):
        known = found.setdefault(_maker(m), m)
        if m["registry_id"] and not known["registry_id"]:
            found[_maker(m)] = m
    return list(found.items())


def _bought(c) -> list[dict]:
    """Each CN code from each maker, with the tonnes each process used."""
    found = {}
    for p in c["processes"]:
        for line in p["precursors"]:
            if good := line["good"]:
                row = found.setdefault(
                    (good["cn_code"], *_maker(good)), {**good, "label": line["label"], "by": {}}
                )
                row["by"][p["id"]] = row["by"].get(p["id"], 0) + line["tonnes"]
    return [found[key] for key in sorted(found)]


def _made(c) -> list[dict]:
    """Each good made here that another process here uses, with the tonnes each one used."""
    found = {}
    for p in c["processes"]:
        for line in p["precursors"]:
            if line["made_in"]:
                row = found.setdefault(
                    line["made_in"], {"cn_code": _code_of(line, c), "by": {}, "made_in": ""}
                )
                row["made_in"] = line["made_in"]
                row["by"][p["id"]] = row["by"].get(p["id"], 0) + line["tonnes"]
    return sorted(found.values(), key=lambda row: row["cn_code"])


def _plan(report):
    """The newest monitoring plan of the report's year, often made after the report."""
    return MonitoringPlan.objects.filter(year=report.year).first()


# --- the sheets -------------------------------------------------------------


def _plant(report, plan) -> tuple[dict, list[tuple]]:
    plant, answers = report.details["plant"], report.details["year"]
    more = report.details.get("eu_file", {})
    latitude, longitude = plant["coordinates"].split(", ")
    made = localtime(report.made_at).date()
    found = {
        "I9": report.year,
        "I28": clean(report.details["operator"], 70),
        "I29": clean(plant["operator_registration"]),
        "I30": clean(more.get("operator_registry_id", ""), 25),
        "I42": clean(plant["registry_id"], 28),
        "I44": clean(plant["name"], 256),
        "I45": "India",  # a UN/LOCODE is only accepted if it is in India
        "I53": plant["unlocode"],
        "I56": Decimal(latitude),
        "I57": Decimal(longitude),
        "I62": f"{plan.year} version {plan.version}" if plan else "",
        "K21": (made - date(1899, 12, 30)).days,  # how Excel counts days
        "M107": False,
    }
    if report.draft:
        found["I43"] = f"DRAFT - the figures stop at {report.run.through:%B %Y}"
    for cell, answer in {
        "I88": "heat",
        "I89": "heat",
        "I90": "zero_rated",
        "I93": "waste_gas",
        "I94": "waste_gas",
        "I95": "waste_gas",
        "I96": "waste_gas",
        "I98": "co2_transfer",
    }.items():
        found[cell] = answers[answer]
    for prefix, first in (("operator_", 33), ("", 47)):
        for part, row in ADDRESS.items():
            found[f"I{first + row}"] = clean(more.get(prefix + part, ""), LIMITS[part])
    if country := more.get("operator_country"):
        found["I31"] = _countries()[country]
    found = {cell: v for cell, v in found.items() if v != ""}
    wanted = {
        "I30": say("The company's number in the CBAM Registry"),
        "I31": say("The country of the company's registered office"),
        "I33:I37": say("The address of the registered office, in parts"),
        "I42": say("The plant's number in the CBAM Registry"),
        "I47:I51": say("The plant's address, in parts"),
        "I62": say("The version of your monitoring plan"),
    }
    parts = {"I33:I37": ("I33", "I34", "I36", "I37"), "I47:I51": ("I47", "I48", "I50", "I51")}
    left = [
        (A, spot, what)
        for spot, what in wanted.items()
        if not all(cell in found for cell in parts.get(spot, (spot,)))
    ]
    return found, [*left, (A, "I67:I83", say("Your verifier"))]


def _streams(c) -> tuple[dict, dict]:
    """Sheet B: each source stream with its factors. Sheet C: the fuel energy of each process."""
    b, energy, row = {}, {}, 17
    for n, p in enumerate(c["processes"]):
        total = Decimal(0)
        for s in p["streams"]:
            b |= {f"{col}{row}": v for col, v in _stream(s, p["name"]).items()}
            total += s["energy"]
            row += 1
        energy[f"M{24 + n}"] = total
    return b, energy


def _stream(s, process) -> dict:
    factor = {name: value for name, value, _ in s["factors"]}
    found = {"E": clean(f"{s['label']} - {process}", 256), "G": "t"}
    if "Net calorific value" in factor:
        amount = s["converted"] if s["converted"] is not None else Decimal(s["amount"])
        if s["factors"][0][2].endswith("/SCM"):
            amount = amount * NORMAL_PER_STANDARD / 1000
            found["G"] = "1000Nm3"
        return found | {
            "D": "Combustion",
            "F": amount,
            "H": s["energy"] * 1000 / amount if amount else Decimal(0),
            "J": factor["Emission factor"],
            "K": "tCO2/TJ",
            "N": factor["Oxidation factor"] * 100,
        }
    amount = s["converted"] if s["converted"] is not None else Decimal(s["amount"])
    if s["carbon"]:
        tonnes = -amount if s["leaves"] else amount
        return found | {"D": "Mass Balance", "F": tonnes, "L": next(iter(factor.values())) / 100}
    return found | {
        "D": "Process emissions",
        "F": amount,
        "J": factor["Emission factor"],
        "K": "tCO2/t",
        "P": factor["Conversion factor"] * 100,
    }


def _selected(c) -> dict:
    """Sheet D: which CN codes are made, used again and bought."""
    rows, found = _codes(), {}
    used = {m["cn_code"] for m in _made(c)}
    for p in c["processes"]:
        for g in p["goods"]:
            row = rows[g["cn_code"]][0]
            found |= {f"L{row}": True, f"M{row}": g["cn_code"] in used}
    return found | {f"N{rows[m['cn_code']][0]}": True for m in _bought(c)}


def _process_names(c) -> dict[str, str]:
    """The names the template makes for the processes, by our id."""
    return {p["id"]: f"P{n}: {clean(p['name'])}" for n, p in enumerate(c["processes"], 1)}


def _processes(c) -> dict:
    """Sheet E: our own processes, not the template's suggested grouping."""
    rows, names = _codes(), _process_names(c)
    found, made_in = {"O45": False}, {}
    for n, p in enumerate(c["processes"]):
        kind = rows[p["goods"][0]["cn_code"]][1]
        found |= {
            f"D{53 + n}": "User-defined production process",
            f"F{53 + n}": clean(p["name"]),
            f"L{53 + n}": kind,
            f"O{53 + n}": False,
        }
        route, own = _route(p["route"], kind)
        found[f"M{53 + n}"] = route
        if own:
            found[f"N{53 + n}"] = own
        made_in |= {g["cn_code"]: names[p["id"]] for g in p["goods"]}
    for n, code in enumerate(sorted(made_in, key=lambda code: rows[code][0])):
        found[f"K{88 + n}"] = made_in[code]
    return found


def _route(route, kind) -> tuple[str, str]:
    """The route from the template's list, and a technology the regulation doesn't name."""
    if kind != "Crude steel":
        return "Generic Production Route", ""
    if route == Process.Route.ELECTRIC_ARC_FURNACE.label:
        return route, ""
    return "Other production routes", route


def _connected(c) -> dict:
    found = {}
    for row, (_, m) in enumerate(_makers(c), 18):
        found |= {
            f"D{row}": _maker_name(m),
            f"H{row}": clean(m["maker"], 70),
            f"J{row}": _countries()[m["country_code"]],
            f"L{row}": True,  # materials, and neither electricity nor heat
            f"M{row}": False,
            f"N{row}": False,
        }
        if m["registry_id"]:
            found[f"F{row}"] = clean(m["registry_id"], 28)
    return found


def _maker_name(m) -> str:
    return clean(f"{m['maker']} {m['plant']}", 256)


def _goods(c, plan) -> tuple[dict, list[tuple]]:
    """Sheet I: the emissions of each process and the tonnes and contents of each good."""
    found, left = {}, []
    told = {p["name"]: p["description"] for p in (plan.details["processes"] if plan else [])}
    for n, p in enumerate(c["processes"]):
        shift = n * PROCESS_ROWS
        found |= {
            f"N{29 + shift}": False,
            f"M{34 + shift}": Decimal(p["own_emissions"]),
        }
        if text := clean(told.get(p["name"], ""), 4000):
            found[f"F{80 + shift}"] = text
        else:
            left.append(
                (
                    GOODS,
                    f"F{80 + shift}",
                    say("What happens in %(name)s, in a few lines", name=p["name"]),
                )
            )
        for row, g in enumerate(p["goods"], 90 + shift):
            found |= {f"F{row}": g["cn_code"], f"P{row}": Decimal(g["output"]), f"O{row}": False}
            if letter := _letter(g):
                found[f"L{row}"] = BENCHMARKS[letter]
            for name in g["asks"]:
                value = g["details"].get(name)
                if name in PARTS and value is not None:
                    found[f"{PARTS[name]}{row}"] = Decimal(value)
                elif name == "pre_consumer":
                    found[f"AM{row}"] = g["scrap_per_tonne"]
                    found[f"AN{row}"] = Decimal(value or 0)
                elif name == "reducing_agent" and value in AGENTS:
                    found[f"AG{row}"] = AGENTS[value]
                elif name == "reducing_agent":
                    why = (
                        say("%(value)s isn't in its list", value=value)
                        if value
                        else say("the report doesn't name one")
                    )
                    what = say(
                        "The main reducing agent behind CN %(code)s: %(why)s",
                        code=format_cn(g["cn_code"]),
                        why=why,
                    )
                    left.append((GOODS, f"AG{row}", what))
    return found, left


def _letter(good) -> str:
    """The benchmark type of a good made here, or nothing if its code has no types. Rolled steel has
    one benchmark for all types, so our report names none, but the template still wants one."""
    letters = re.findall("[A-Z]", _codes()[good["cn_code"]][3])
    if good["allocation"]["route"] or not letters:
        return good["allocation"]["route"]
    if "J" in letters:
        alloys = sum(Decimal(good["details"].get(name) or 0) for name in ALLOYS)
        return "J" if alloys >= allocation.HIGH_ALLOY else "H"
    return "E"


def _materials(c, report) -> tuple[dict, dict, list[tuple]]:
    """Sheets J and K: what each material brings with it, and how much of it each process used."""
    numbers = {p["id"]: n for n, p in enumerate(c["processes"])}
    makers = {_maker(m): f"Inst{n}: {_maker_name(m)}" for n, (_, m) in enumerate(_makers(c), 1)}
    codes = _codes()
    j, k, left, listed = {}, {}, [], []
    for n, m in enumerate(_made(c)):
        p = _process(c, m["made_in"])
        good, row = p["goods"][0], 20 + n
        letter = _letter(good)
        mark = BENCHMARKS[letter][:3] if letter else ""
        # the name the template makes in sheet I
        j[f"D{row}"] = (
            f"{m['cn_code']}-{numbers[p['id']] + 1}-1{mark}: {codes[m['cn_code']][2][:40]}"
        )
        listed.append((m["cn_code"], n + 1, m["by"]))
        rest = Decimal(good["output"]) - sum(m["by"].values())
        if rest:
            what = say(
                "Tonnes of CN %(code)s that left the plant. %(rest)s t wasn't used here, and what you don't enter counts as stock",
                code=format_cn(m["cn_code"]),
                rest=_plain(rest),
            )
            left.append((MATERIALS, f"W{row}", what))
    rules = allocation.EU_2025_2620_V1
    for n, m in enumerate(_bought(c)):
        row = 232 + n
        buying = allocation.Bought(
            m["cn_code"],
            m["country_code"],
            sum(m["by"].values()),
            Decimal(m["free_allocation"]) if m["free_allocation"] else None,
        )
        ruleset = RULESETS[report.run.ruleset]
        j |= {
            f"H{row}": m["cn_code"],
            f"K{row}": clean(m["label"]),
            f"O{row}": makers[_maker(m)],  # the name the template makes in sheet F
            f"S{row}": report.year,
            f"V{row}": buying.tonnes,
            f"W{row}": Decimal(0),
            f"Z{row}": "Actual" if m["value"] == "actual" else "Default",
        }
        if m["value"] == "actual":
            j[f"AA{row}"] = Decimal(m["per_tonne"])
            j[f"AC{row}"] = allocation.bought_allocation(buying, report.year, ruleset, rules)
        if m["country_code"] not in allocation.EXEMPT:
            letter = allocation.default_benchmark(
                m["cn_code"], m["country_code"], report.year, ruleset, rules
            ).route
            if letter and m["value"] == "default":
                j[f"M{row}"] = BENCHMARKS[letter]
            elif letter:
                what = say(
                    "The benchmark type of CN %(code)s from %(maker)s, from their verification report",
                    code=format_cn(m["cn_code"]),
                    maker=m["maker"],
                )
                left.append((MATERIALS, f"M{row}", what))
        listed.append((m["cn_code"], 201 + n, m["by"]))
    listed.sort(key=lambda row: row[:2])  # the order the template puts them in
    for n, code in enumerate(dict.fromkeys(code for code, *_ in listed)):
        row, used = 18 + n, {}
        same = [by for found, _, by in listed if found == code]
        for by in same:
            for pid, tonnes in by.items():
                used[pid] = used.get(pid, 0) + tonnes
        k |= {f"{_column(13 + numbers[pid])}{row}": tonnes for pid, tonnes in used.items()}
        if len(same) > 1:
            k[f"J{row}"] = True  # averaged over the plant: (EU) 2025/2547, Article 14(2)
    for n, (code, _, by) in enumerate(listed):
        if sum(code == other for other, *_ in listed) > 1:
            k[f"L{228 + n}"] = sum(by.values())
    return j, k, left


def _column(number) -> str:
    return chr(64 + number) if number <= 26 else "A" + chr(64 + number - 26)


# --- the file ---------------------------------------------------------------


def clean(text, limit=None) -> str:
    """Only what the template allows: 0-9, a-z, A-Z and . \\ - ' " & (user manual, page 6)."""
    text = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode()
    text = re.sub(r"[/_+]", "-", text.replace("%", " percent"))
    text = re.sub(r"""[^0-9A-Za-z.\\\-'"& ]""", " ", text)
    return " ".join(text.split())[:limit].strip()


def _plain(number) -> str:
    return f"{round(Decimal(number), 3).normalize():f}"


@cache
def _parts() -> dict[str, str]:
    """Sheet name -> its file inside the workbook."""
    with zipfile.ZipFile(FILE) as z:
        book = z.read("xl/workbook.xml").decode()
        links = z.read("xl/_rels/workbook.xml.rels").decode()
    target = {}
    for tag in re.findall(r"<Relationship [^>]*>", links):
        target[re.search(r' Id="([^"]+)"', tag)[1]] = re.search(r' Target="([^"]+)"', tag)[1]
    return {
        re.search(r' name="([^"]+)"', tag)[1].replace("&amp;", "&"): "xl/"
        + target[re.search(r' r:id="([^"]+)"', tag)[1]]
        for tag in re.findall(r"<sheet [^>]*>", book)
    }


@cache
def _codes() -> dict[str, tuple[int, str, str, str]]:
    """CN code -> its row in sheet D, its kind of good, its description and the letters of the
    benchmark types to choose from, such as (C)(D)(E). All from the template."""
    with zipfile.ZipFile(FILE) as z:
        selector = z.read(_parts()["D_CN_selector"]).decode()
        lists = z.read(_parts()["DefaultCNinfo"]).decode()
        words = _words(z)
    rows = {
        code: int(row)
        for row, code in re.findall(r'<c r="X(\d+)"[^>]*>.*?<v>(\d{8})</v>', selector)
    }
    found = {}
    for row in re.findall(r"<row .*?</row>", lists, re.DOTALL):
        values = {col: _value(cell, words) for col, cell in _cells_in(row)}
        if (code := values.get("D", "")) in rows:
            found[code] = (rows[code], values["F"], values["E"], values.get("Q", ""))
    return found


@cache
def _countries() -> dict[str, str]:
    """ISO code -> the name in the template's list."""
    with zipfile.ZipFile(FILE) as z:
        sheet, words = z.read(_parts()["c_CodeLists"]).decode(), _words(z)
    found = {}
    for row in re.findall(r"<row .*?</row>", sheet, re.DOTALL):
        values = {col: _value(cell, words) for col, cell in _cells_in(row)}
        if re.fullmatch("[A-Z]{2}", values.get("E", "")) and values.get("F"):
            found.setdefault(values["E"], values["F"])
    return found


def _words(z) -> list[str]:
    text = z.read("xl/sharedStrings.xml").decode()
    return [
        _unescape("".join(re.findall(r"<t(?: [^>]*)?>(.*?)</t>", item, re.DOTALL)))
        for item in re.findall(r"<si>(.*?)</si>", text, re.DOTALL)
    ]


def _cells_in(row) -> list[tuple[str, str]]:
    found = re.findall(r'(<c r="([A-Z]+)\d+"(?:[^>]*/>|.*?</c>))', row, re.DOTALL)
    return [(col, cell) for cell, col in found]


def _value(cell, words) -> str:
    value = re.search(r"<v>(.*?)</v>", cell, re.DOTALL)
    if not value:
        return ""
    return words[int(value[1])] if ' t="s"' in cell else _unescape(value[1])


def _unescape(text) -> str:
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def fill(sheets: dict[str, dict[str, object]]) -> bytes:
    """The template with these values in it. Everything else is copied as it is."""
    files = {_parts()[name]: values for name, values in sheets.items()}
    out = io.BytesIO()
    with zipfile.ZipFile(FILE) as old, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as new:
        for info in old.infolist():
            data = old.read(info)
            if info.filename in files:
                data = _put(data.decode(), files[info.filename]).encode()
            elif info.filename == "xl/workbook.xml":  # the saved results are the empty template's
                data = data.replace(b"<calcPr ", b'<calcPr fullCalcOnLoad="1" ', 1)
            new.writestr(info, data, zipfile.ZIP_DEFLATED)
    return out.getvalue()


def _put(sheet: str, values: dict[str, object]) -> str:
    spots = []
    for ref, value in values.items():
        start = sheet.find(f'<c r="{ref}"')
        if start < 0:
            raise ValueError(f"the template has no cell {ref}")
        end = sheet.index(">", start) + 1
        if sheet[end - 2] != "/":
            end = sheet.index("</c>", end) + 4
        if "<f" in sheet[start:end]:
            raise ValueError(f"{ref} is a formula")
        style = re.search(r' s="\d+"', sheet[start:end])
        spots.append((start, end, ref, style[0] if style else "", value))
    done, last = [], 0
    for start, end, ref, style, value in sorted(spots):
        done += [sheet[last:start], f'<c r="{ref}"{style}{_typed(value)}</c>']
        last = end
    return "".join([*done, sheet[last:]])


def _typed(value) -> str:
    if isinstance(value, bool):
        return f' t="b"><v>{int(value)}</v>'
    if isinstance(value, int | Decimal):
        return f"><v>{value:f}</v>" if isinstance(value, Decimal) else f"><v>{value}</v>"
    return f' t="inlineStr"><is><t xml:space="preserve">{escape(value)}</t></is>'
