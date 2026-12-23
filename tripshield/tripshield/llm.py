"""Step 6 of RAG: write the answer using ONLY the retrieved sections.

With Azure OpenAI configured, a chat model writes the answer.
Without it, an extractive fallback quotes the most relevant sentences.
"""
import json
import re
import urllib.request
from typing import List, Tuple

from . import config
from .knowledge import Chunk
from .retriever import tokenize

NOT_FOUND = ("I don't have that information in our policy documents, so I'd rather not guess. "
             "Our customer support team can help you with this one.")

SYSTEM_PROMPT = f"""You are TripShield, a travel insurance assistant for flight delay cover.
Rules:
- Answer ONLY from the numbered context sections. Do not use outside knowledge.
- Write 2-5 short, customer-friendly sentences.
- End with "Source:" followed by the section citation(s) you used, exactly as given.
- If the context does not answer the question, reply exactly: "{NOT_FOUND}"
- You explain rules only. Never say a claim is approved or will be paid; the payout platform decides."""


def generate(question: str, hits: List[Tuple[Chunk, float, float]]) -> str:
    if config.llm_enabled():
        return _azure_chat(question, hits)
    return _extractive(question, hits)


def _azure_chat(question, hits) -> str:
    context = "\n\n".join(f"[{i}] {c.citation}\n{c.text}" for i, (c, _, _) in enumerate(hits, 1))
    body = {
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"Context:\n{context}\n\nQuestion: {question}"},
        ],
        "temperature": 0,
        "max_tokens": 400,
    }
    url = (f"{config.AZURE_OPENAI_ENDPOINT}/openai/deployments/{config.AZURE_OPENAI_DEPLOYMENT}"
           f"/chat/completions?api-version={config.AZURE_OPENAI_API_VERSION}")
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "api-key": config.AZURE_OPENAI_API_KEY})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)["choices"][0]["message"]["content"].strip()


def _extractive(question, hits) -> str:
    """Pick the sentences from the best section that share the most words with the question."""
    best = hits[0][0]
    q = set(tokenize(question))
    sents = [s.strip(" -") for s in re.split(r"(?<=[.!?])\s+|\n", best.text) if s.strip(" -")]
    scored = sorted(range(len(sents)), key=lambda i: -len(q & set(tokenize(sents[i]))))
    keep = sorted(scored[:3]) if len(sents) > 3 else list(range(len(sents)))
    body = " ".join(re.sub(r"^\d+\.\s*", "", sents[i]) for i in keep)
    return f"{body}\n\nSource: {best.citation}"
