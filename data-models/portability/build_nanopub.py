#!/usr/bin/env python
"""
build_nanopub.py
----------------
Writes a nanopublication (https://nanopub.net/) for each exhibition listed in NANOPUBS, from
the same data as build_linked_art.py.

    data-models/nanopub/<id>.trig        unsigned, rebuilt from the CSV files
    data-models/nanopub/test/<id>.trig   signed copy that was sent to the test server

Usage
    python data-models/portability/build_nanopub.py                  build the unsigned files
    python data-models/portability/build_nanopub.py --setup          once: create the signing key for CREATOR
    python data-models/portability/build_nanopub.py --publish-test   build, sign, send to the TEST server

The key is stored in .nanopub in the home folder of the user. The private key (id_rsa) must never be
shared or added to the repository. The nanopub package needs Python 3.12 or later.

There is no option for the real network on purpose: a published nanopublication cannot be changed.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

from rdflib import Dataset, Literal, Namespace, URIRef
from rdflib.namespace import DCTERMS, FOAF, PROV, RDF, RDFS, XSD

from build import ROOT, check_entities, load_entities
from build_linked_art import DEFAULT_BASE, NATURAL_OBJECT, Exporter, ExportError

OUT = ROOT / "data-models" / "nanopub"
CREATOR = URIRef("https://orcid.org/0000-0002-8579-9717")
CREATOR_NAME = "Simon Worthington"
LICENSE = URIRef("https://creativecommons.org/publicdomain/zero/1.0/")

NANOPUBS = {
    "EXH001": {
        "sources": ["https://d-nb.info/957409494", "http://www.wikidata.org/entity/Q141747732"],
        "note": "Title, dates and venue follow the sources. The organizer is not named in them; the project team "
                "recorded the museum that hosted the exhibition. The list of artworks was taken from the exhibition "
                "catalogue, which covers both venues (Hannover and Dresden); it was not checked separately for Hannover.",
    },
}

CRM = Namespace("http://www.cidoc-crm.org/cidoc-crm/")
LA = Namespace("https://linked.art/ns/terms/")
NP = Namespace("http://www.nanopub.org/nschema#")
NPX = Namespace("http://purl.org/nanopub/x/")
# Temporary address, replaced by the permanent one (with a checksum of the content) when signing.
THIS = Namespace("http://purl.org/nanopub/temp/np/")
NANOPUB = URIRef(str(THIS))
GRAPHS = [THIS[n] for n in ("Head", "assertion", "provenance", "pubinfo")]

# Linked Art property -> (CIDOC CRM property, class of the value)
LINKS = {
    "classified_as": (CRM["P2_has_type"], CRM["E55_Type"]),
    "took_place_at": (CRM["P7_took_place_at"], CRM["E53_Place"]),
    "carried_out_by": (CRM["P14_carried_out_by"], None),
    "participant": (CRM["P11_had_participant"], None),
    "part_of": (CRM["P9i_forms_part_of"], CRM["E7_Activity"]),
}
ACTORS = {"Person": CRM["E21_Person"], "Group": CRM["E74_Group"]}
HANDLED = {*LINKS, "@context", "id", "type", "_label", "equivalent", "timespan", "subject_of", "used_specific_object"}
LEFT_OUT = {"identified_by"}  # the title is the label


def add_assertion(g, record: dict, by_id: dict[str, dict]) -> None:
    unknown = set(record) - HANDLED - LEFT_OUT
    if unknown:
        raise ExportError(f"no nanopublication export for {sorted(unknown)}")

    def describe(node: dict, rdf_class: URIRef) -> URIRef:
        uri = URIRef(node["id"])
        g.add((uri, RDF.type, rdf_class))
        g.add((uri, RDFS.label, Literal(node["_label"])))
        for same in by_id.get(node["id"], {}).get("equivalent", []):
            g.add((uri, LA["equivalent"], URIRef(same["id"])))
        return uri

    exhibition = describe(record, CRM["E7_Activity"])
    for key, (prop, rdf_class) in LINKS.items():
        values = record.get(key, [])
        for node in values if isinstance(values, list) else [values]:
            g.add((exhibition, prop, describe(node, rdf_class or ACTORS[node["type"]])))
    for text in record.get("subject_of", []):
        for carrier in text["digitally_carried_by"]:
            for page in carrier["access_point"]:
                g.add((exhibition, CRM["P129i_is_subject_of"], URIRef(page["id"])))
                g.add((URIRef(page["id"]), RDF.type, CRM["E73_Information_Object"]))
                g.add((URIRef(page["id"]), RDFS.label, Literal(text["_label"])))
    for shown in record.get("used_specific_object", []):  # a Set; its members point to it
        for item in by_id.values():
            if any(s["id"] == shown["id"] for s in item.get("member_of", [])):
                natural = NATURAL_OBJECT in item.get("classified_as", [])
                rdf_class = CRM["E19_Physical_Object" if natural else "E22_Human-Made_Object"]
                g.add((exhibition, CRM["P16_used_specific_object"], describe(item, rdf_class)))
    if span := record.get("timespan"):
        g.add((exhibition, CRM["P4_has_time-span"], THIS["timespan"]))
        g.add((THIS["timespan"], RDF.type, CRM["E52_Time-Span"]))
        for key, prop in (("begin_of_the_begin", "P82a_begin_of_the_begin"), ("end_of_the_end", "P82b_end_of_the_end")):
            if key in span:
                g.add((THIS["timespan"], CRM[prop], Literal(span[key], datatype=XSD.dateTime)))


def build(record: dict, by_id: dict[str, dict], config: dict, created: Literal) -> Dataset:
    ds = Dataset()
    for prefix, ns in (("this", THIS), ("np", NP), ("npx", NPX), ("crm", CRM), ("la", LA), ("prov", PROV),
                       ("dcterms", DCTERMS), ("foaf", FOAF)):
        ds.bind(prefix, ns)
    head, assertion, provenance, pubinfo = GRAPHS

    g = ds.graph(head)
    g.add((NANOPUB, RDF.type, NP["Nanopublication"]))
    g.add((NANOPUB, NP["hasAssertion"], assertion))
    g.add((NANOPUB, NP["hasProvenance"], provenance))
    g.add((NANOPUB, NP["hasPublicationInfo"], pubinfo))

    add_assertion(ds.graph(assertion), record, by_id)

    g = ds.graph(provenance)
    g.add((assertion, PROV["wasAttributedTo"], CREATOR))
    g.add((assertion, RDFS.comment, Literal(config["note"], lang="en")))
    for source in config["sources"]:
        g.add((assertion, PROV["wasDerivedFrom"], URIRef(source)))

    g = ds.graph(pubinfo)
    g.add((NANOPUB, RDFS.label, Literal(f"Exhibition: {record['_label']}")))
    g.add((NANOPUB, DCTERMS["created"], created))
    g.add((NANOPUB, DCTERMS["creator"], CREATOR))
    g.add((NANOPUB, DCTERMS["license"], LICENSE))
    g.add((CREATOR, FOAF["name"], Literal(CREATOR_NAME)))
    return ds


def quads(ds: Dataset) -> set:
    return {(s, p, o, str(getattr(c, "identifier", c))) for s, p, o, c in ds.quads((None, None, None, None))}


def read(path: Path) -> Dataset:
    ds = Dataset()
    ds.parse(data=path.read_text(encoding="utf-8"), format="trig")
    return ds


def write_unsigned(local_id: str, record: dict, by_id: dict[str, dict]) -> Path:
    config, path = NANOPUBS[local_id], OUT / f"{local_id}.trig"
    if path.exists():  # keep the file and its date if the content is the same
        old = read(path)
        old_date = next((o for _, _, o, _ in old.quads((NANOPUB, DCTERMS["created"], None, None))), None)
        if old_date is not None and quads(build(record, by_id, config, old_date)) == quads(old):
            print(f"{path.relative_to(ROOT)} is up to date")
            return path
    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    ds = build(record, by_id, config, Literal(now, datatype=XSD.dateTime))
    text = ds.serialize(format="trig")
    check = Dataset()
    check.parse(data=text, format="trig")
    if quads(check) != quads(ds) or {q[3] for q in quads(check)} != {str(g) for g in GRAPHS}:
        raise ExportError(f"{local_id}: the TriG text does not read back as four complete graphs")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {path.relative_to(ROOT)} ({len(quads(ds))} statements, unsigned)")
    return path


def setup() -> None:
    """Create the signing key and profile. Replaces 'np setup', whose --keypair default fails in nanopub 2.3.0."""
    from nanopub.definitions import USER_CONFIG_DIR
    from nanopub.profile import Profile, generate_keyfiles

    private_key, public_key = USER_CONFIG_DIR / "id_rsa", USER_CONFIG_DIR / "id_rsa.pub"
    existing = [p for p in (private_key, public_key, USER_CONFIG_DIR / "profile.yml") if p.exists()]
    if existing:
        raise ExportError(f"{', '.join(map(str, existing))} already exists; nothing was changed")
    generate_keyfiles(USER_CONFIG_DIR)
    Profile(str(CREATOR), CREATOR_NAME, private_key, public_key).store(USER_CONFIG_DIR)
    print(f"created the signing key and profile for {CREATOR_NAME} in {USER_CONFIG_DIR}")


def publish_test(local_id: str, path: Path) -> None:
    from nanopub import Nanopub, NanopubConf, load_profile
    from nanopub.profile import ProfileError

    try:
        profile = load_profile()
    except ProfileError:
        raise ExportError("no nanopub profile found; run this script once with --setup") from None
    if str(profile.agent_id) != str(CREATOR):
        raise ExportError(f"the nanopub profile belongs to {profile.agent_id}, but the creator is {CREATOR}")
    signed = Nanopub(rdf=read(path), conf=NanopubConf(profile=profile, use_test_server=True))
    signed.pubinfo.add((NANOPUB, RDF.type, NPX["ExampleNanopub"]))  # marks it as a test for everyone who finds it
    signed.sign()
    if not signed.is_valid:
        raise ExportError(f"{local_id}: the signed nanopublication is not valid")
    target = OUT / "test" / path.name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(signed.serialize(format="trig"), encoding="utf-8", newline="\n")
    print(f"signed {target.relative_to(ROOT)}")
    signed.publish()
    print(f"sent to the test server as {signed.source_uri}")
    print(f"  view: {signed.conf.use_server}{str(signed.source_uri).rsplit('/', 1)[-1]}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Build nanopublications for exhibitions")
    parser.add_argument("--publish-test", action="store_true", help="also sign them and send them to the test server")
    parser.add_argument("--setup", action="store_true", help="create the signing key and profile, then stop")
    args = parser.parse_args()
    if args.setup:
        try:
            setup()
        except ExportError as e:
            print(f"Stopped:\n  {e}")
            return 1
        return 0

    problems: list[str] = []
    ents = load_entities(problems)
    check_entities(ents, problems)
    try:
        if problems:
            raise ExportError("\n  ".join(problems))
        records = Exporter(ents, DEFAULT_BASE).run()
        by_id = {r["id"]: r for r in records.values()}
        for local_id in NANOPUBS:
            path = write_unsigned(local_id, records[("event", local_id)], by_id)
            if args.publish_test:
                publish_test(local_id, path)
    except ExportError as e:
        print(f"Stopped:\n  {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
