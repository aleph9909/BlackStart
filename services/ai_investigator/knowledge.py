"""Read only fixed engineering sources. Each returned section identifies its content hash."""

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

DOCS = frozenset(
    {
        "PHYSICS",
        "CONTROLS",
        "PROTOCOLS",
        "EDGE_GATEWAY",
        "TELEMETRY_PIPELINE",
        "OBSERVABILITY",
        "FAULT_LABORATORY",
        "DIGITAL_TWIN",
        "SAFETY_MODEL",
        "FAILURE_MODEL",
        "DOMAIN_MODEL",
        "ARCHITECTURE",
    }
)
DEFAULT_DOCS = Path(__file__).resolve().parents[2] / "docs"
_TERMS = re.compile(r"[a-z0-9]+")
_HEADING = re.compile(r"^#{1,6} (.+)$")


@dataclass(frozen=True)
class Section:
    path: str
    heading: str
    line: int
    excerpt: str
    source_revision: str


def search(root: Path, query: str, document: str | None) -> list[Section]:
    terms = set(_TERMS.findall(query.lower()))
    root = root.resolve()
    hits: list[tuple[int, Section]] = []
    for name in sorted(DOCS if document is None else {document} & DOCS):
        path = root / f"{name}.md"
        if path.resolve().parent != root or path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as stream:
            data = stream.read(64 * 1024 + 1)
        if len(data) > 64 * 1024:
            continue
        lines = data.decode().splitlines()
        revision = "sha256:" + hashlib.sha256(data).hexdigest()
        headings = [
            (i, match[1]) for i, line in enumerate(lines) if (match := _HEADING.match(line))
        ]
        if not headings:
            continue
        for (index, heading), (end, _) in zip(
            headings, [*headings[1:], (len(lines), "")], strict=True
        ):
            body = "\n".join(lines[index + 1 : end]).strip()
            heading_score = len(terms & set(_TERMS.findall(heading.lower())))
            body_score = len(terms & set(_TERMS.findall(body.lower())))
            if heading_score or body_score:
                hits.append(
                    (
                        4 * heading_score + body_score,
                        Section(f"docs/{name}.md", heading, index + 1, body[:1400], revision),
                    )
                )
    return [section for _, section in sorted(hits, key=lambda item: -item[0])[:4]]
