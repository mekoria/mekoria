"""Checks spec/context.jsonld and spec/vocab.ttl against the examples."""

import json
from pathlib import Path

import pytest
import rdflib
from pyld import jsonld
from rdflib.namespace import RDF, RDFS

SPEC = Path(__file__).resolve().parents[2] / "spec"
MEK = "https://mekoria.dev/ns#"
PROV = "http://www.w3.org/ns/prov#"
BASE = "https://cell.example/"
CONTEXT = json.loads((SPEC / "context.jsonld").read_text(encoding="utf-8"))["@context"]
RECORD_TYPES = [path.stem for path in sorted((SPEC / "examples").glob("*.json"))]


def example(record_type: str) -> dict:
    path = SPEC / "examples" / f"{record_type}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def expanded(record: dict) -> dict:
    """Return the record as one expanded JSON-LD node."""
    (node,) = jsonld.expand({"@context": CONTEXT, **record}, {"base": BASE})
    return node


def ids(values: list[dict]) -> list[str]:
    return [value["@id"] for value in values]


@pytest.mark.parametrize("record_type", RECORD_TYPES)
def test_context_maps_every_field_of_the_example(record_type):
    record = example(record_type)
    node = expanded(record)

    mapped = set(node) - {"@id", "@type"}
    fields = {name for name, value in record.items() if value is not None}
    assert len(mapped) == len(fields - {"id", "type"})
    assert node["@id"] == BASE + record["id"]
    assert node["@type"] == [MEK + record_type.capitalize()]


def test_version_is_a_specialization_of_its_document_generated_at_occurred_at():
    version = example("version")
    node = expanded(version)

    assert ids(node[PROV + "specializationOf"]) == [BASE + version["document_id"]]
    assert node[PROV + "generatedAtTime"][0]["@value"] == version["occurred_at"]


def test_event_is_associated_with_its_actor_and_started_at_occurred_at():
    event = example("event")
    node = expanded(event)

    assert ids(node[PROV + "wasAssociatedWith"]) == [BASE + event["actor_id"]]
    assert node[PROV + "startedAtTime"][0]["@value"] == event["occurred_at"]


def test_the_content_of_an_embedded_event_has_the_terms_of_that_of_a_version():
    version = example("version")
    event = {
        **example("event"),
        "action": "embedded",
        "target_id": version["id"],
        "content": version["content"],
    }
    del event["source_id"], event["recipients"]

    assert expanded(event)[MEK + "content"] == expanded(version)[MEK + "content"]


def test_edge_is_the_qualified_derivation_of_its_subject_from_its_object():
    edge = example("edge")
    node = expanded(edge)

    assert ids(node[PROV + "entity"]) == [BASE + edge["object_id"]]
    assert ids(node["@reverse"][PROV + "qualifiedDerivation"]) == [
        BASE + edge["subject_id"]
    ]


def test_tombstone_invalidated_its_target():
    tombstone = example("tombstone")
    node = expanded(tombstone)

    assert ids(node[PROV + "invalidated"]) == [BASE + tombstone["target_id"]]
    assert ids(node[PROV + "wasAssociatedWith"]) == [BASE + tombstone["actor_id"]]


def test_the_two_version_fields_get_their_own_terms():
    """Section 5 of the spec names these two exceptions to the naming rule."""
    content = expanded(example("version"))[MEK + "content"][0]
    connector = expanded(example("source"))[MEK + "connector"][0]

    assert content[MEK + "ocfl_version"][0]["@value"] == "v2"
    assert connector[MEK + "connector_version"][0]["@value"] == "0.1.0"


def test_vocabulary_declares_each_record_type_with_its_prov_superclass():
    graph = rdflib.Graph().parse(SPEC / "vocab.ttl", format="turtle")
    superclasses = {
        str(subject).removeprefix(MEK): {
            str(parent).removeprefix(PROV)
            for parent in graph.objects(subject, RDFS.subClassOf)
        }
        for subject in graph.subjects(RDF.type, RDFS.Class)
    }

    assert superclasses == {
        "Source": set(),
        "Document": {"Entity"},
        "Version": {"Entity"},
        "Edge": {"Derivation"},
        "Event": {"Activity"},
        "Person": {"Agent"},
        "Decision": set(),
        "Tombstone": {"Activity"},
    }
