"""Generate a deterministic contract corpus for LexGuard runtime testing."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


PREAMBLE = """SERVICE AGREEMENT

This Service Agreement is entered into by Alpha Corp (the \"Client\") and Beta Services Ltd (the \"Provider\"). The parties agree to the following terms.

"""

CLAUSE_TEMPLATES = (
    "Scope of services. The Provider will perform the services described in the applicable statement of work and will use personnel with the skills reasonably necessary to meet the agreed deliverables. The Provider will notify the Client promptly if it identifies an assumption, dependency, or instruction that is likely to affect scope, cost, or timing.",
    "Client responsibilities. The Client will provide timely access to its personnel, systems, premises, and information that the Provider reasonably needs to perform the services. The Provider will not be responsible for delay caused by the Client's failure to provide an agreed dependency, unless the Provider could reasonably have avoided or mitigated the delay.",
    "Deliverables and acceptance. The Provider will submit each deliverable in the format and by the milestone date stated in the statement of work. The Client will review a deliverable within ten business days and will identify any material failure to meet the agreed specifications; a deliverable will be deemed accepted if no written rejection is provided within that period.",
    "Fees and payment. The Client will pay the fees stated in the statement of work, together with any applicable taxes that are legally chargeable. The Provider may invoice approved expenses supported by reasonable records, and undisputed invoices are payable within thirty days after receipt.",
    "Confidentiality. Each party will use the other party's confidential information only to perform or receive the services and will protect it using at least reasonable care. This obligation does not apply to information that is public without breach, already lawfully known, independently developed, or lawfully received from a third party without a duty of confidence.",
    "Intellectual property. Each party retains ownership of materials, methods, software, and know-how that it owned or developed independently before this agreement. Upon payment of the applicable fees, the Provider grants the Client a perpetual, non-exclusive license to use the project-specific deliverables internally for the Client's business, subject to any third-party license terms disclosed in writing.",
    "Data protection and compliance. The parties will comply with laws applicable to their performance of this agreement, including data-protection and anti-corruption requirements. The Provider will maintain reasonable administrative, technical, and organizational safeguards for personal information processed on the Client's behalf and will notify the Client without undue delay after confirming a material security incident.",
    "Warranties and limitation of liability. The Provider warrants that the services will be performed with reasonable skill and care and that the deliverables will materially conform to the agreed specifications when delivered. Except for fraud, willful misconduct, confidentiality breaches, or liabilities that cannot lawfully be limited, neither party will be liable for indirect or consequential loss, and each party's aggregate liability will not exceed the fees paid or payable under the relevant statement of work.",
    "Term and termination. This agreement begins on the effective date and continues until the services are completed or it is terminated under this clause. Either party may terminate for material breach if the breach is not cured within thirty days after written notice, and either party may terminate immediately if the other party becomes insolvent or ceases substantial business operations.",
    "Dispute resolution and general terms. The parties will first refer any dispute to their contract managers and attempt in good faith to resolve it within fifteen business days. This agreement is the entire agreement about its subject matter, may be amended only in a written instrument signed by both parties, and is governed by the law stated in the applicable statement of work.",
)


def contract_text(clause_count: int) -> str:
    parts = []
    for number in range(1, clause_count + 1):
        sentence = CLAUSE_TEMPLATES[(number - 1) % len(CLAUSE_TEMPLATES)]
        parts.append(f"{number}. {sentence}")
    return "\n\n".join(parts) + "\n"


def generate(output_dir: Path, minimum: int, maximum: int) -> list[dict[str, object]]:
    if minimum < 1 or maximum < minimum:
        raise ValueError("Clause range must satisfy 1 <= min <= max.")
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest: list[dict[str, object]] = []
    for stale in output_dir.glob("contract_*-clauses_with-preamble.txt"):
        stale.unlink()
    for count in range(minimum, maximum + 1):
        filename = f"contract_{count:02d}-clauses_without-preamble.txt"
        path = output_dir / filename
        text = contract_text(count)
        path.write_text(text, encoding="utf-8")
        manifest.append(
            {
                "filename": filename,
                "clause_count": count,
                "has_preamble": False,
                "characters": len(text),
            }
        )
    (output_dir / "manifest.json").write_text(
        json.dumps({"cases": manifest}, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("contracts/test_suite"))
    parser.add_argument("--min-clauses", type=int, default=1)
    parser.add_argument("--max-clauses", type=int, default=50)
    args = parser.parse_args()
    cases = generate(args.output_dir, args.min_clauses, args.max_clauses)
    print(f"Generated {len(cases)} no-preamble contracts in {args.output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
