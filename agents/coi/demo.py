"""Seed and demonstrate a repeatable, fictional COI graph without Groq."""
from __future__ import annotations

from collections import Counter

from .builder import ingest_document
from .conflict_agent import ConflictOfInterestAgent
from .domain import TRIGGERS
from .graph_manager import LexGraph

DEMO_DOC = {
    "id": "SYNTHETIC_DEMO_COI_V1",
    "filename": "SYNTHETIC_DEMO_ONLY",
    "type": "synthetic_demo",
}

COMPANY_COUNT = 100
PERSON_COUNT = 50
COMPANY_PREFIXES = ("Alpha", "Beta", "Gamma", "Delta", "Epsilon", "Zeta", "Eta", "Theta", "Iota", "Kappa")
COMPANY_SUFFIXES = ("Org", "Labs", "Systems", "Energy", "Analytics", "Capital", "Logistics", "Ventures", "Networks", "Services")
PEOPLE = (
    "Anurag", "Aarav", "Aditi", "Arjun", "Ishita", "Kabir", "Meera", "Neel", "Riya", "Vivaan",
    "Aanya", "Dev", "Diya", "Ira", "Kian", "Mira", "Nikhil", "Reva", "Samar", "Tara",
    "Aman", "Avni", "Eshan", "Ishan", "Kiara", "Milan", "Naina", "Om", "Pari", "Rohan",
    "Sana", "Tanish", "Uma", "Varun", "Yash", "Zoya", "Advik", "Bhavya", "Charu", "Dhruv",
    "Gauri", "Harsh", "Jaya", "Kavya", "Laksh", "Manav", "Navya", "Pranav", "Rhea", "Tejas",
)
BRIDGE_TYPES = (
    "PARENT_OF", "SUBSIDIARY_OF", "AFFILIATED_WITH", "PARTNER_OF", "CONTRACT_WITH",
    "JOINT_VENTURE_WITH", "MERGED_WITH", "ACQUIRES", "INVESTS_IN", "SUPPLIES_TO",
)


def _company(number: int) -> str:
    index = number - 1
    return f"{COMPANY_PREFIXES[index // len(COMPANY_SUFFIXES)]} {COMPANY_SUFFIXES[index % len(COMPANY_SUFFIXES)]}"


def _person(number: int) -> str:
    return f"{PEOPLE[number - 1]} Demo"


def _relationship(source: str, target: str, kind: str, evidence: str) -> dict:
    return {"from": source, "to": target, "type": kind, "evidence": evidence, "verified": True}


def build_demo_clauses() -> tuple[list[dict], dict]:
    """Build exactly 100 fictional companies, 50 people, and varied edges."""
    clauses = []
    severity_counts: Counter[str] = Counter()
    conflict_types = ("SHARED_DIRECTOR", "DISPUTE_WITH", "COMPETES_WITH", "LITIGATING_AGAINST")

    for pair_index in range(PERSON_COUNT):
        first_num = pair_index * 2 + 1
        second_num = first_num + 1
        first, second, person = _company(first_num), _company(second_num), _person(pair_index + 1)
        kind = conflict_types[pair_index % len(conflict_types)]
        severity_counts[TRIGGERS[kind]] += 1
        text = (
            f"SYNTHETIC DEMO ONLY: {first} and {second} have a seeded {kind.lower()} relationship. "
            f"{person} is a fictional associated person for this demonstration."
        )
        entities = [
            {"name": first, "label": "Company"},
            {"name": second, "label": "Company"},
            {"name": person, "label": "Person"},
        ]
        relationships = [
            _relationship(first, second, kind, f"SYNTHETIC DEMO ONLY: seeded {kind} relationship between {first} and {second}."),
        ]
        if kind == "SHARED_DIRECTOR":
            relationships.extend([
                _relationship(person, first, "BOARD_MEMBER_OF", f"SYNTHETIC DEMO ONLY: {person} is a board member of {first}."),
                _relationship(person, second, "BOARD_MEMBER_OF", f"SYNTHETIC DEMO ONLY: {person} is a board member of {second}."),
            ])
        elif kind in {"DISPUTE_WITH", "COMPETES_WITH"}:
            relationships.append(_relationship(person, first, "CONSULTANT_FOR", f"SYNTHETIC DEMO ONLY: {person} consults for {first}."))
        else:
            relationships.append(_relationship(person, first, "REPRESENTS", f"SYNTHETIC DEMO ONLY: {person} represents {first} in the fictional dispute."))
        clauses.append({
            "clause_id": f"PAIR-{pair_index + 1:03d}",
            "section": "Synthetic demo data",
            "text": text,
            "entities": entities,
            "relationships": relationships,
        })

    # Add a second network layer with ten types of ordinary corporate links.
    for index, kind in enumerate(BRIDGE_TYPES):
        first_num = index * 10 + 1
        second_num = first_num + 4
        first, second = _company(first_num), _company(second_num)
        evidence = f"SYNTHETIC DEMO ONLY: {first} has a fictional {kind.lower()} relationship with {second}."
        clauses.append({
            "clause_id": f"NETWORK-{index + 1:02d}",
            "section": "Synthetic demo data",
            "text": evidence,
            "entities": [{"name": first, "label": "Company"}, {"name": second, "label": "Company"}],
            "relationships": [_relationship(first, second, kind, evidence)],
        })

    # Dedicated high-severity fixture used by the sample conflict-of-interest contract.
    asterion = "Asterion Data Systems Private Limited"
    blackthorn = "Blackthorn Strategic Services Private Limited"
    rohan = "Rohan Mehta"
    kavya = "Kavya Mehta"
    evidence = (
        "SYNTHETIC DEMO ONLY: Rohan Mehta is fictional; Kavya Mehta is his fictional spouse, "
        "owns 40% of Blackthorn Strategic Services Private Limited, and Rohan oversees "
        "Asterion Data Systems Private Limited's procurement engagement. The companies are "
        "seeded as litigating against one another solely to demonstrate a HIGH COI result."
    )
    clauses.append({
        "clause_id": "ASTERION-BLACKTHORN-HIGH-COI",
        "section": "Synthetic demo data",
        "text": evidence,
        "entities": [
            {"name": asterion, "label": "Company"},
            {"name": blackthorn, "label": "Company"},
            {"name": rohan, "label": "Person"},
            {"name": kavya, "label": "Person"},
        ],
        "relationships": [
            _relationship(asterion, blackthorn, "LITIGATING_AGAINST", evidence),
            _relationship(rohan, asterion, "BOARD_MEMBER_OF", evidence),
            _relationship(kavya, blackthorn, "OWNS", evidence),
            _relationship(rohan, kavya, "RELATED_TO", evidence),
        ],
    })
    severity_counts["HIGH"] += 1

    return clauses, dict(severity_counts)


def seed_demo_graph(graph: LexGraph | None = None) -> dict:
    """Replace the single synthetic fixture document; reruns are idempotent."""
    clauses, severity_counts = build_demo_clauses()
    if graph is not None:
        graph.setup_schema()
        result = ingest_document(DEMO_DOC, clauses, graph=graph)
        old_names = [
            *[f"Demo Company {number:03d} Ltd" for number in range(1, 101)],
            *[f"Demo Person {number:03d}" for number in range(1, 51)],
            "Asterion Demo Holdings", "Bluehaven Demo Systems", "Cedarline Demo Logistics",
            "Dovetail Demo Analytics", "Emberfield Demo Energy", "Glasswave Demo Labs",
            "Fernwick Demo Capital", "Jordan Example",
        ]
        with graph.driver.session(database=graph.database) as session:
            deleted = session.run(
                "MATCH (e:COIEntity) WHERE e.name IN $names "
                "AND NOT EXISTS { MATCH (e)-[:EXTRACTED_FROM]->(:COIClause) } "
                "WITH e DETACH DELETE e RETURN count(e) AS deleted",
                names=old_names,
            ).single()["deleted"]
    else:
        with LexGraph() as local_graph:
            return seed_demo_graph(local_graph)
    return {
        **result,
        "companies": COMPANY_COUNT + 2,
        "people": PERSON_COUNT + 2,
        "relationships": sum(len(clause["relationships"]) for clause in clauses),
        "conflict_severity_relationships": severity_counts,
        "old_generic_entities_removed": deleted,
    }


def run_demo() -> None:
    with LexGraph() as graph:
        seeded = seed_demo_graph(graph)
        print("SYNTHETIC DEMO ONLY - all companies, people, relationships, and evidence are fictional.")
        print(
            f"Seed status: {seeded['status']}; companies: {seeded['companies']}; people: {seeded['people']}; "
            f"relationships: {seeded['relationships']}; conflict types by severity: {seeded['conflict_severity_relationships']}"
        )
        examples = (
            (_company(1), _company(2)),  # LOW / shared director
            (_company(3), _company(4)),  # MEDIUM / dispute
            (_company(7), _company(8)),  # HIGH / litigation
            ("Asterion Data Systems Private Limited", "Blackthorn Strategic Services Private Limited"),
        )
        agent = ConflictOfInterestAgent(graph=graph)
        for client, counterparty in examples:
            report = agent.run(
                client_entity=client,
                counterparty_entity=counterparty,
                doc_id=DEMO_DOC["id"],
            ).to_dict()
            print(
                f"{client} <-> {counterparty}: status={report['status']}, "
                f"conflict_flag={report['conflict_flag']}, severity={report['severity']}, "
                f"findings={len(report['findings'])}"
            )


if __name__ == "__main__":
    run_demo()
