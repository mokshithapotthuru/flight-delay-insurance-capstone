"""Step 1-2 of RAG: load the policy documents and split them into sections."""
import re
from dataclasses import dataclass
from pathlib import Path
from typing import List

from . import config


@dataclass
class Chunk:
    chunk_id: str      # e.g. "02_exclusions#2.6"
    doc_title: str     # e.g. "Exclusions"
    section: str       # e.g. "2.6 Losses this policy does not pay for"
    text: str

    @property
    def citation(self) -> str:
        return f"{self.doc_title}, section {self.section}"


def load_chunks(docs_dir: Path = config.DOCS_DIR) -> List[Chunk]:
    chunks: List[Chunk] = []
    for path in sorted(Path(docs_dir).glob("*.md")):
        title, section, lines = path.stem, None, []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("# "):
                title = line[2:].strip()
            elif line.startswith("## "):
                if section:
                    chunks.append(_make(path, title, section, lines))
                section, lines = line[3:].strip(), []
            elif section is not None:
                lines.append(line)
        if section:
            chunks.append(_make(path, title, section, lines))
    return chunks


def _make(path: Path, title: str, section: str, lines: List[str]) -> Chunk:
    num = section.split()[0]
    text = re.sub(r"\n{2,}", "\n", "\n".join(lines)).strip()
    return Chunk(f"{path.stem}#{num}", title, section, text)
