#!/usr/bin/env python
"""
build_linked_art.py
-------------------
Exports the CSV data as Linked Art JSON-LD (https://linked.art/), one file per record.

Reads the same data as build.py (data-models/import/*.csv, checked against wikibase-model.json)
and writes data-models/linked-art/<folder>/<id>.json.

Nothing is written unless
    - every record is valid against the official Linked Art 1.0 JSON schemas,
    - every link between records points to a record that exists,
    - every statement was either exported or is listed in NOT_EXPORTED.

Usage
    python data-models/portability/build_linked_art.py
    python data-models/portability/build_linked_art.py --base https://example.org/data/
"""

from __future__ import annotations

import argparse
import calendar
import json
import re
import sys
import urllib.request
from pathlib import Path
from urllib.parse import quote

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

from build import CLASSES, ROOT, Entity, Stmt, check_entities, load_entities

OUT = ROOT / "data-models" / "linked-art"
SCHEMA_CACHE = ROOT / "local" / "linked-art-schema"
SCHEMA_URL = "https://linked.art/api/1.0/schema/"
CONTEXT = "https://linked.art/ns/v1/linked-art.json"
DEFAULT_BASE = "https://nfdi4culture.github.io/linked-open-exhibition/data-models/linked-art/"

AAT = "http://vocab.getty.edu/aat/"
WIKIDATA = "http://www.wikidata.org/entity/"

# model class -> (output folder and schema name, Linked Art class)
TARGET = {
    "artwork": ("object", "HumanMadeObject"),
    "work": ("object", "HumanMadeObject"),
    "natural_object": ("object", "HumanMadeObject"),
    "person": ("person", "Person"),
    "organization": ("group", "Group"),
    "place": ("place", "Place"),
    "material": ("concept", "Material"),
    "object_type": ("concept", "Type"),
    "exhibition": ("event", "Activity"),
    "catalogue": ("text", "LinguisticObject"),
}
FOLDERS = sorted({folder for folder, _ in TARGET.values()} | {"set", "image"})

# (class or "*", property) -> why it is left out
NOT_EXPORTED = {
    ("exhibition", "exhibition_catalogue"): "inverse of catalogue_of, which is exported as 'about'",
    **{("catalogue", p): "no Linked Art mapping in the model"
       for p in ("subtitle", "publisher", "publication_date", "isbn13", "dnb_edition_id", "described_at_url")},
}
# qualifiers of appears_in_catalogue describe the extraction work, not the artwork
WORKFLOW_QUALIFIERS = {"scan_page", "scan_region", "extraction_method", "review_status", "note"}


class ExportError(Exception):
    pass


# --------------------------------------------------------------------------------------
# Building blocks
# --------------------------------------------------------------------------------------
def aat(number: str, label: str, meta: dict | None = None) -> dict:
    concept = {"id": AAT + number, "type": "Type", "_label": label}
    if meta:
        concept["classified_as"] = [meta]
    return concept


PRIMARY_NAME = aat("300404670", "Primary Name")
DISPLAY_NAME = aat("300404669", "Display Name")
SYSTEM_NUMBER = aat("300435704", "System-Assigned Number")
ACCESSION_NUMBER = aat("300312355", "Accession Number")
CATALOGUE_NUMBER = aat("300404620", "Catalogue Number")
DOI = aat("300417432", "DOI")
ORCID = {"id": WIKIDATA + "Q51044", "type": "Type", "_label": "ORCID"}
BRIEF_TEXT = aat("300418049", "Brief Text")
TYPE_OF_WORK = aat("300435443", "Type of Work")
NOTE = aat("300027200", "Note", BRIEF_TEXT)
MATERIALS_STATEMENT = aat("300435429", "Materials Statement", BRIEF_TEXT)
PAGINATION_STATEMENT = aat("300435440", "Pagination Statement", BRIEF_TEXT)
BIBLIOGRAPHY_STATEMENT = aat("300026497", "Bibliography Statement", BRIEF_TEXT)
ARTWORK = aat("300133025", "Artwork")
NATURAL_OBJECT = aat("300404125", "Natural Object")
EXHIBITING = aat("300054766", "Exhibiting")
TRAVELLING_EXHIBITION = aat("300054773", "Exhibiting in Multiple Locations")
EXHIBITION_COLLECTION = aat("300378926", "Exhibition Collection")
EXHIBITION_CATALOGUE = aat("300026096", "Exhibition Catalogue")
DIGITAL_IMAGE = aat("300215302", "Digital Image")
WEB_PAGE = aat("300264578", "Web Page")
DIMENSIONS = {"height": aat("300055644", "Height"), "width": aat("300055647", "Width"), "depth": aat("300072633", "Depth")}
CENTIMETRES = {"id": AAT + "300379098", "type": "MeasurementUnit", "_label": "centimeters"}
LANGUAGES = {"en": {"id": AAT + "300388277", "type": "Language", "_label": "English"},
             "de": {"id": AAT + "300388344", "type": "Language", "_label": "German"}}


def name(content: str, kind: dict = PRIMARY_NAME, lang: str | None = None) -> dict:
    out = {"type": "Name", "classified_as": [kind], "content": content}
    if lang:
        out["language"] = [LANGUAGES[lang]]
    return out


def identifier(content: str, kind: dict) -> dict:
    return {"type": "Identifier", "classified_as": [kind], "content": content}


def statement(content: str, kind: dict, title: str | None = None) -> dict:
    out = {"type": "LinguisticObject", "classified_as": [kind], "content": content}
    if title:
        out["identified_by"] = [name(title, DISPLAY_NAME)]
    return out


def bounds(value: str) -> tuple[str, str]:
    """First and last second of a date: YYYY, YYYY-MM, YYYY-MM-DD or a decade such as 1970s."""
    if m := re.fullmatch(r"(\d{3})0s", value):
        first, last = f"{m[1]}0-01-01", f"{m[1]}9-12-31"
    elif re.fullmatch(r"\d{4}", value):
        first, last = f"{value}-01-01", f"{value}-12-31"
    elif (m := re.fullmatch(r"(\d{4})-(\d{2})", value)) and 1 <= int(m[2]) <= 12:
        first, last = f"{value}-01", f"{value}-{calendar.monthrange(int(m[1]), int(m[2]))[1]:02d}"
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        first = last = value
    else:
        raise ExportError(f"date '{value}' is not YYYY, YYYY-MM, YYYY-MM-DD or a decade; use start_date and end_date for a range")
    return f"{first}T00:00:00Z", f"{last}T23:59:59Z"


class Statements:
    """Hands out the statements of an entity and remembers which ones were used."""

    def __init__(self, ent: Entity):
        self.ent = ent
        self.rest = list(ent.stmts)

    def all(self, prop: str) -> list[Stmt]:
        found = [s for s in self.rest if s.prop == prop]
        self.rest = [s for s in self.rest if s.prop != prop]
        return found

    def values(self, prop: str) -> list[str]:
        return [s.value for s in self.all(prop)]

    def one(self, prop: str) -> str | None:
        return next(iter(self.values(prop)), None)

    def finish(self) -> None:
        left = sorted({s.prop for s in self.rest if (self.ent.cls, s.prop) not in NOT_EXPORTED})
        if left:
            raise ExportError(f"{self.ent.id} ({self.ent.cls}): no Linked Art export for {left}. "
                              "Add it to build_linked_art.py or to NOT_EXPORTED.")


# --------------------------------------------------------------------------------------
# Records
# --------------------------------------------------------------------------------------
class Exporter:
    def __init__(self, ents: dict[str, Entity], base: str):
        self.ents = ents
        self.base = base.rstrip("/") + "/"
        self.records: dict[tuple[str, str], dict] = {}
        self.parents = {s.value for e in ents.values() for s in e.stmts if s.prop == "part_of_exhibition"}
        self.shown = {s.value for e in ents.values() for s in e.stmts if s.prop == "exhibited_at"}

    def uri(self, folder: str, local_id: str) -> str:
        return f"{self.base}{folder}/{local_id}.json"

    def label(self, ent: Entity) -> str:
        return ent.labels.get("en") or next((s.value for s in ent.stmts if s.prop == "title"), ent.id)

    def ref(self, local_id: str) -> dict:
        ent = self.ents[local_id]
        folder, la_class = TARGET[ent.cls]
        return {"id": self.uri(folder, local_id), "type": la_class, "_label": self.label(ent)}

    def set_ref(self, exhibition_id: str) -> dict:
        return {"id": self.uri("set", f"{exhibition_id}-objects"), "type": "Set",
                "_label": f"Objects in {self.label(self.ents[exhibition_id])}"}

    def add(self, folder: str, local_id: str, la_class: str, label: str, body: dict) -> None:
        record = {"@context": CONTEXT, "id": self.uri(folder, local_id), "type": la_class, "_label": label}
        record.update({k: v for k, v in body.items() if v})
        self.records[(folder, local_id)] = record

    def timespan(self, st: Statements) -> dict | None:
        single, start, end, text = (st.one(p) for p in ("inception", "start_date", "end_date", "date_text"))
        span = {"type": "TimeSpan"}
        if text:
            span["identified_by"] = [name(text, DISPLAY_NAME)]
        if single or start:
            span["begin_of_the_begin"] = bounds(single or start)[0]
        if single or end:
            span["end_of_the_end"] = bounds(single or end)[1]
        return span if len(span) > 1 else None

    def common(self, ent: Entity, st: Statements, la_class: str) -> dict:
        """Names, identifiers and links to other datasets."""
        titles = st.values("title")
        if titles:
            names = [name(t) for t in titles]
        elif ent.labels.get("de") and ent.labels["de"] != ent.labels["en"]:
            names = [name(text, lang=lang) for lang, text in ent.labels.items()]
        else:
            names = [name(ent.labels["en"])]
        ids = [identifier(ent.id, SYSTEM_NUMBER)]
        ids += [identifier(v, ACCESSION_NUMBER) for v in st.values("inventory_number")]
        ids += [identifier(v, ORCID) for v in st.values("orcid_id")]
        ids += [identifier(v, DOI) for v in st.values("doi")]
        same = [prefix + v for prop, prefix in (("wikidata_qid", WIKIDATA), ("gnd_id", "https://d-nb.info/gnd/"),
                                                ("ulan_id", "http://vocab.getty.edu/ulan/"), ("ror_id", "https://ror.org/"),
                                                ("aat_id", AAT)) for v in st.values(prop)]
        images = [{"type": "VisualItem", "digitally_shown_by": [
            {"type": "DigitalObject", "classified_as": [DIGITAL_IMAGE], "access_point": [{"id": url, "type": "DigitalObject"}]}]}
            for url in st.values("image_url")]
        return {"identified_by": names + ids, "equivalent": [{"id": u, "type": la_class} for u in same], "representation": images}

    def production(self, local_id: str) -> dict:
        ent = self.ents[local_id]
        st = Statements(ent)
        out = {"type": "Production", "_label": self.label(ent), "identified_by": [identifier(ent.id, SYSTEM_NUMBER)],
               "timespan": self.timespan(st),
               "took_place_at": [self.ref(v) for v in st.values("location")],
               "carried_out_by": [self.ref(v) for v in st.values("creator")]}
        st.finish()
        return {k: v for k, v in out.items() if v}

    def showing(self, s: Stmt) -> dict | None:
        """What the exhibition catalogue says about one object in one exhibition (the qualifiers of 'Exhibited at')."""
        quals = dict(s.quals)
        if not quals:
            return None
        exhibition = self.ref(s.value)
        names, texts = [], []
        if v := quals.pop("title_as_exhibited", None):
            names.append(name(v))
        if v := quals.pop("catalogue_number", None):
            names.append(identifier(v, CATALOGUE_NUMBER))
        if v := quals.pop("catalogue_page", None):
            texts.append(statement(v, PAGINATION_STATEMENT, "Page(s) in the exhibition catalogue"))
        if v := quals.pop("note", None):
            texts.append(statement(v, NOTE))
        if quals:
            raise ExportError(f"no Linked Art export for the qualifiers {sorted(quals)} of exhibited_at")
        out = {"type": "Activity", "_label": f"Showing in {exhibition['_label']}", "classified_as": [EXHIBITING],
               "identified_by": names, "referred_to_by": texts, "part_of": exhibition}
        return {k: v for k, v in out.items() if v}

    def physical_object(self, ent: Entity) -> None:
        st = Statements(ent)
        body = self.common(ent, st, "HumanMadeObject")
        kinds = {"artwork": [ARTWORK], "natural_object": [NATURAL_OBJECT]}.get(ent.cls, [])
        kinds = kinds + [{**self.ref(v), "classified_as": [TYPE_OF_WORK]} for v in st.values("instance_of")]
        texts = [statement(v, NOTE, "Object type as stated") for v in st.values("object_type_text")]
        texts += [statement(v, MATERIALS_STATEMENT) for v in st.values("materials_text")]
        for s in st.all("appears_in_catalogue"):
            unknown = {q for q, _ in s.quals} - WORKFLOW_QUALIFIERS
            if unknown:
                raise ExportError(f"{ent.id}: no Linked Art export for the qualifiers {sorted(unknown)} of appears_in_catalogue")
            citation = statement(self.label(self.ents[s.value]), BIBLIOGRAPHY_STATEMENT, "Appears in exhibition catalogue")
            if citation not in texts:  # one row per scanned page
                texts.append(citation)
        shows = []
        notations = st.values("iconclass")
        if notations:
            label = f"Visual content of {self.label(ent)}"
            self.add("image", ent.id, "VisualItem", label, {
                "identified_by": [name(label)],
                "represents_instance_of_type": [{"id": "https://iconclass.org/" + quote(n, safe=""), "type": "Type",
                                                 "_label": f"Iconclass {n}"} for n in notations]})
            shows = [{"id": self.uri("image", ent.id), "type": "VisualItem", "_label": label}]
        exhibited = st.all("exhibited_at")
        production = st.one("produced_by")
        location = st.one("location")
        body.update({
            "classified_as": kinds,
            "referred_to_by": texts,
            "produced_by": self.production(production) if production else None,
            "made_of": [self.ref(v) for v in st.values("made_from_material")],
            "dimension": [{"type": "Dimension", "classified_as": [kind], "value": float(v), "unit": CENTIMETRES}
                          for prop, kind in DIMENSIONS.items() for v in st.values(prop)],
            "current_location": self.ref(location) if location else None,
            "shows": shows,
            "member_of": [self.set_ref(s.value) for s in exhibited],
            "used_for": [a for s in exhibited if (a := self.showing(s))],
        })
        st.finish()
        self.add("object", ent.id, "HumanMadeObject", self.label(ent), body)

    def exhibition(self, ent: Entity) -> None:
        st = Statements(ent)
        body = self.common(ent, st, "Activity")
        parent = st.one("part_of_exhibition")
        body.update({
            "classified_as": [TRAVELLING_EXHIBITION if ent.id in self.parents else EXHIBITING],
            "timespan": self.timespan(st),
            "took_place_at": [self.ref(v) for v in st.values("location")],
            "carried_out_by": [self.ref(v) for v in st.values("organizer")],
            "participant": [self.ref(v) for v in st.values("participant")],
            "subject_of": [{"type": "LinguisticObject", "_label": "Official website", "digitally_carried_by": [
                {"type": "DigitalObject", "classified_as": [WEB_PAGE], "access_point": [{"id": url, "type": "DigitalObject"}]}]}
                for url in st.values("official_website")],
            "part_of": self.ref(parent) if parent else None,
            "used_specific_object": [self.set_ref(ent.id)] if ent.id in self.shown else [],
        })
        st.finish()
        self.add("event", ent.id, "Activity", self.label(ent), body)
        if ent.id in self.shown:
            ref = self.set_ref(ent.id)
            self.add("set", f"{ent.id}-objects", "Set", ref["_label"],
                     {"classified_as": [EXHIBITION_COLLECTION], "identified_by": [name(ref["_label"])]})

    def exhibition_catalogue(self, ent: Entity) -> None:
        st = Statements(ent)
        body = self.common(ent, st, "LinguisticObject")
        authors = [self.ref(v) for v in st.values("author")]
        body.update({
            "classified_as": [EXHIBITION_CATALOGUE],
            "about": [self.ref(v) for v in st.values("catalogue_of")],
            "created_by": {"type": "Creation", "carried_out_by": authors} if authors else None,
        })
        st.finish()
        self.add("text", ent.id, "LinguisticObject", self.label(ent), body)

    def simple(self, ent: Entity) -> None:
        folder, la_class = TARGET[ent.cls]
        st = Statements(ent)
        body = self.common(ent, st, la_class)
        st.finish()
        self.add(folder, ent.id, la_class, self.label(ent), body)

    def run(self) -> dict[tuple[str, str], dict]:
        used = {s.value for e in self.ents.values() for s in e.stmts if s.prop == "produced_by"}
        for ent in self.ents.values():
            if ent.cls == "production":
                if ent.id not in used:
                    raise ExportError(f"{ent.id}: no artwork or work points to this production, so it would be lost")
            elif ent.cls in ("artwork", "work", "natural_object"):
                self.physical_object(ent)
            elif ent.cls == "exhibition":
                self.exhibition(ent)
            elif ent.cls == "catalogue":
                self.exhibition_catalogue(ent)
            elif ent.cls in TARGET:
                self.simple(ent)
            else:
                raise ExportError(f"{ent.id}: no Linked Art export for class '{ent.cls}'")
        return self.records


# --------------------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------------------
def load_schema(schema_name: str) -> dict:
    path = SCHEMA_CACHE / f"{schema_name}.json"
    if not path.exists():
        request = urllib.request.Request(f"{SCHEMA_URL}{schema_name}.json", headers={"User-Agent": "linked-open-exhibition"})
        with urllib.request.urlopen(request, timeout=60) as response:
            content = response.read()
        json.loads(content)
        SCHEMA_CACHE.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return json.loads(path.read_text(encoding="utf-8"))


def validate(records: dict[tuple[str, str], dict], base: str) -> list[str]:
    schemas = {n: load_schema(n) for n in [*FOLDERS, "core"]}
    registry = Registry().with_resources((s["$id"], Resource.from_contents(s)) for s in schemas.values())
    validators = {f: Draft202012Validator(schemas[f], registry=registry, format_checker=FormatChecker()) for f in FOLDERS}
    known = {r["id"] for r in records.values()}
    problems = []

    def links(node):
        if isinstance(node, dict):
            if str(node.get("id", "")).startswith(base):
                yield node["id"]
            for value in node.values():
                yield from links(value)
        elif isinstance(node, list):
            for value in node:
                yield from links(value)

    for (folder, local_id), record in records.items():
        for e in validators[folder].iter_errors(record):
            problems.append(f"{folder}/{local_id}: {e.json_path}: {e.message[:300]}")
        problems += [f"{folder}/{local_id}: link to missing record {u}" for u in links(record) if u not in known]
    return problems


def write(records: dict[tuple[str, str], dict]) -> None:
    for folder in FOLDERS:
        target = OUT / folder
        wanted = {f"{local_id}.json" for f, local_id in records if f == folder}
        if target.exists():
            for old in target.glob("*.json"):
                if old.name not in wanted:
                    old.unlink()
        if wanted:
            target.mkdir(parents=True, exist_ok=True)
    for (folder, local_id), record in records.items():
        text = json.dumps(record, indent=2, ensure_ascii=False) + "\n"
        (OUT / folder / f"{local_id}.json").write_text(text, encoding="utf-8", newline="\n")


def main() -> int:
    parser = argparse.ArgumentParser(description="Export the CSV data as Linked Art JSON-LD")
    parser.add_argument("--base", default=DEFAULT_BASE, help=f"start of all record URIs (default: {DEFAULT_BASE})")
    args = parser.parse_args()

    problems: list[str] = []
    ents = load_entities(problems)
    check_entities(ents, problems)
    if not problems:
        try:
            exporter = Exporter(ents, args.base)
            records = exporter.run()
            problems = validate(records, exporter.base)
        except ExportError as e:
            problems = [str(e)]
    if problems:
        print(f"{len(problems)} problem(s), nothing written:", *problems[:50], sep="\n  ")
        return 1
    write(records)
    counts = {f: sum(1 for folder, _ in records if folder == f) for f in FOLDERS}
    print(f"{len(records)} Linked Art records valid and written to {OUT.relative_to(ROOT)}: "
          + ", ".join(f"{n} {f}" for f, n in counts.items() if n))
    return 0


if __name__ == "__main__":
    sys.exit(main())
