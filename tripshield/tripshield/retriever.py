"""Step 3-5 of RAG: index the sections and retrieve the closest ones.

LocalRetriever  : TF-IDF with synonyms, standard library only (works offline).
AzureRetriever  : Azure OpenAI embeddings + cosine similarity (search by meaning).
On Databricks, the same role is played by Databricks Vector Search
(see databricks/tripshield_rag_databricks.py).
"""
import json
import math
import re
import urllib.request
from collections import Counter
from typing import Dict, List, Tuple

from . import config
from .knowledge import Chunk

STOP = set("""a an the is are was were be been being am do does did of to in on at for from by with
and or but if then so that this these those it its i me my we our you your he she they them their
what which who whom how when where why can could would should will shall may might must have has had
not no yes any some all about into than too very just get got there here also as up out over under
much many more most such own same other per each only because still even please tell know want like
really already ok hi hello thanks thank give show explain let us say said happens anything something""".split())

# Map everyday words to the words used in the policy documents.
SYNONYMS = {
    "late": "delay", "delayed": "delay", "delays": "delay", "lateness": "delay",
    "paid": "payout", "pay": "payout", "payment": "payout", "payments": "payout", "money": "payout",
    "compensation": "payout", "compensated": "payout", "payouts": "payout", "reimburse": "payout",
    "cancelled": "cancel", "canceled": "cancel", "cancellation": "cancel", "cancellations": "cancel",
    "bought": "purchase", "buy": "purchase", "buying": "purchase", "purchased": "purchase",
    "hours": "hour", "hrs": "hour", "hr": "hour", "mins": "minute", "min": "minute", "minutes": "minute",
    "covered": "cover", "coverage": "cover", "covers": "cover", "insured": "cover",
    "eligible": "eligible", "eligibility": "eligible", "qualify": "eligible", "qualifies": "eligible",
    "excluded": "exclusion", "exclusions": "exclusion", "exclude": "exclusion",
    "currencies": "currency", "rupees": "inr", "rupee": "inr", "dollars": "usd", "euros": "eur", "euro": "eur",
    "rules": "rule", "changed": "change", "changes": "change",
    "plans": "plan", "luggage": "baggage", "bags": "baggage", "receive": "payout",
    "claims": "claim", "qualifying": "eligible", "left": "depart", "departed": "depart",
    "reimbursed": "payout", "refund": "payout",
    "longer": "length", "long": "length", "increase": "change", "bigger": "change", "higher": "change",
}
# Phrases rewritten before tokenizing.
PHRASES = [(r"\b(not|isn'?t|aren'?t|never)\s+(be\s+)?covered\b", " exclusion "),
           (r"\bdon'?t\s+cover\b", " exclusion "),
           (r"\bhow\s+(soon|quickly|fast)\b", " how long take "),
           (r"\bwhen\s+will\s+i\s+(get|receive)\b", " how long take payout ")]
# Words that appear almost everywhere; they do not decide whether a section answers the question.
GENERIC = {"policy", "plan", "flight", "insurance", "tripshield", "cover", "payout"}


def tokenize(text: str) -> List[str]:
    out = []
    text = text.lower()
    for pat, rep in PHRASES:
        text = re.sub(pat, rep, text)
    for w in re.findall(r"[a-z0-9]+", text):
        w = SYNONYMS.get(w, w)
        if w in STOP or len(w) < 2:
            continue
        for suf in ("ies", "ing", "ed", "es", "s"):
            if len(w) > 4 and w.endswith(suf) and w not in SYNONYMS.values():
                w = w[: -len(suf)] + ("y" if suf == "ies" else "")
                break
        out.append(w)
    return out


class LocalRetriever:
    def __init__(self, chunks: List[Chunk]):
        self.chunks = chunks
        # The section heading is counted twice: headings say what a section is about.
        docs = [tokenize(f"{c.doc_title} {c.section} {c.section} {c.text}") for c in chunks]
        n = len(docs)
        df = Counter(t for d in docs for t in set(d))
        self.idf = {t: math.log((n + 1) / (c + 0.5)) + 1 for t, c in df.items()}
        self.vecs = [self._vec(Counter(d)) for d in docs]
        self.sets = [set(d) for d in docs]
        # Word pairs in each heading, e.g. "cancelled flights" -> ("cancel", "flight").
        self.head_pairs = [{frozenset(p) for p in zip(h, h[1:])} for h in (tokenize(c.section) for c in chunks)]

    def _vec(self, tf: Counter) -> Dict[str, float]:
        v = {t: (1 + math.log(c)) * self.idf.get(t, 0.0) for t, c in tf.items()}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {t: x / norm for t, x in v.items()}

    def search(self, query: str, k: int = config.TOP_K) -> List[Tuple[Chunk, float, float]]:
        """Return (chunk, similarity, coverage). Coverage = share of the question's
        important words found in that section (used to decide when to decline)."""
        q = tokenize(query)
        qv = self._vec(Counter(q))
        key = [t for t in set(q) if t not in GENERIC] or list(set(q))
        key_w = sum(self.idf.get(t, 3.0) for t in key) or 1.0
        q_pairs = {frozenset(p) for p in zip(q, q[1:])}
        res, rank = [], {}
        for c, v, s, hp in zip(self.chunks, self.vecs, self.sets, self.head_pairs):
            sim = sum(w * v.get(t, 0.0) for t, w in qv.items())
            cov = sum(self.idf.get(t, 3.0) for t in key if t in s) / key_w
            res.append((c, sim, cov))
            rank[c.chunk_id] = sim * (0.5 + cov) + 0.3 * len(q_pairs & hp)
        res.sort(key=lambda r: rank[r[0].chunk_id], reverse=True)
        return res[:k]


class AzureRetriever:
    """Embeds every section once with Azure OpenAI and searches by cosine similarity."""

    def __init__(self, chunks: List[Chunk]):
        self.chunks = chunks
        self.local = LocalRetriever(chunks)  # still used for the coverage check
        self.vecs = _embed([f"{c.doc_title} - {c.section}\n{c.text}" for c in chunks])

    def search(self, query: str, k: int = config.TOP_K):
        qv = _embed([query])[0]
        cov = {c.chunk_id: cv for c, _, cv in self.local.search(query, k=len(self.chunks))}
        res = [(c, _cos(qv, v), cov[c.chunk_id]) for c, v in zip(self.chunks, self.vecs)]
        res.sort(key=lambda r: r[1], reverse=True)
        return res[:k]


def _cos(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)) or 1.0)


def _embed(texts: List[str]) -> List[List[float]]:
    url = (f"{config.AZURE_OPENAI_ENDPOINT}/openai/deployments/{config.AZURE_OPENAI_EMBED_DEPLOYMENT}"
           f"/embeddings?api-version={config.AZURE_OPENAI_API_VERSION}")
    req = urllib.request.Request(url, data=json.dumps({"input": texts}).encode(),
                                 headers={"Content-Type": "application/json", "api-key": config.AZURE_OPENAI_API_KEY})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.load(r)["data"]
    return [d["embedding"] for d in sorted(data, key=lambda d: d["index"])]


def build_retriever(chunks: List[Chunk]):
    if config.llm_enabled() and config.AZURE_OPENAI_EMBED_DEPLOYMENT:
        return AzureRetriever(chunks)
    return LocalRetriever(chunks)
