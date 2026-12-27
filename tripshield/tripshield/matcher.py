"""Learns how customers ask from data/knowledge_bank.json and matches new questions to it.

Three steps, standard library only:
1. Clean-up: lower-case, expand short forms ("hrs" -> hours, "u" -> you).
2. Spelling correction: words that are not in the vocabulary of the policy documents and the
   example questions are corrected to the closest known word ("cancled" -> cancelled,
   "premuim" -> premium). Numbers and IDs are never changed.
3. Matching: every example question is turned into character 3-gram and word vectors (TF-IDF).
   A new question is compared with all examples; each topic scores its best-matching example.
   Character patterns make the match robust to typos and word forms; word vectors (with the
   retriever's synonyms) make it robust to word order and extra words.
Adding examples to knowledge_bank.json is how the chatbot learns new ways of asking.
"""
import json
import math
import re
from collections import Counter
from difflib import get_close_matches
from pathlib import Path
from typing import Dict, List, Tuple

from . import config
from .retriever import STOP, tokenize

SHORT_FORMS = {
    "hrs": "hours", "hr": "hour", "hrz": "hours", "mins": "minutes", "min": "minutes", "u": "you", "ur": "your",
    "r": "are", "pls": "please", "plz": "please", "amt": "amount", "info": "information", "tkt": "ticket",
    "flt": "flight", "y": "why", "wat": "what", "wht": "what", "abt": "about", "bcz": "because", "coz": "because",
    "cuz": "because", "thx": "thanks", "ty": "thanks", "nd": "and", "n": "and", "dnt": "dont", "cant": "cannot",
    "wont": "will not", "im": "i am", "ive": "i have", "dont": "do not", "doesnt": "does not", "didnt": "did not",
    "isnt": "is not", "wasnt": "was not", "rs": "rupees", "inr": "inr", "usd": "usd", "eur": "eur",
    "canceled": "cancelled", "cancelation": "cancellation", "aeroplane": "flight", "plane": "flight",
    "airplane": "flight", "flite": "flight", "refundable": "refund", "compensate": "compensation",
}
EXTRA_WORDS = """hello thanks thank bye okay please help flight flights delay delayed late cancel cancelled
cancellation covered cover payout paid pay money claim plan plans basic standard premium policy hours hour
minutes minute rupees euros dollars currency refund baggage luggage hotel meals weather strike airline
airport january december today tomorrow yesterday week day days compensation insurance eligible""".split()


COMMON_WORDS = set('''a about above across actual actually after again against ago all almost alone along already also although always am among an and another any anybody anyone anything anyway anywhere are area around as ask asked asking at away back bad be became because become been before began behind being below best better between big bill bills bit both bought bring brought but buy buying by call called came can cannot care case cases cause certain change changed check checking checked checkout city clear close come comes coming company could count counted counting country course cover coverage covers day days dear did different do does doing done down during each early easy either else end enough even ever every everyone everything exact exactly example except explain fact far fast few final find fine first five for found four free friend from full fully gave get gets getting give given gives giving go goes going gone good got great group had half handy happen happened happening happens hard has have having he hear heard help her here high him his hold holding home hope how however i if important in include included including info inside instead into is it its itself just keep kind kindly know known last late later latest least leave left less let level like likely line list little live long longer look looking lose loss lost lot low lower lowest made main make makes making many match matching matter may maybe me mean means meant mind mine minor money month more most much must my myself name named near nearly need needed needs never new next nice no none nor not nothing now number of off often old on once one only open or order other others our out over own part past pay paying people per perhaps place plus point possible problem put quite rather read real really reason received recent report reports result results right same saw say says second see seem seen send sent set several shall she short should show showed side simple since small so some someone something sometimes soon sorry start still stop such suppose sure take taken tell than that the their them then there these they thing things think this those though three through till time times to today together told too took total track tracking true try trying two under understand until up upon us use used useful using usually very wait want wanted was way we week weeks well went were what whatever when where whether which while who whole whom whose why will with within without word words work worked working works worst would write wrong yes yet you your yours route routes airport airports worse highest most least best average'''.split())


def _clean(text: str) -> str:
    text = text.lower().replace("’", "'")
    text = re.sub(r"[^a-z0-9'₹€$ ]+", " ", text)
    words = [SHORT_FORMS.get(w.replace("'", ""), w.replace("'", "")) for w in text.split()]
    return " ".join(words)


def _ngrams(text: str, n: int = 3) -> Counter:
    grams = Counter()
    for w in text.split():
        if w in STOP:
            continue
        w = f" {w} "
        grams.update(w[i:i + n] for i in range(max(len(w) - n + 1, 1)))
    return grams


class Matcher:
    def __init__(self, bank_path: Path = config.DATA_DIR / "knowledge_bank.json", doc_texts: List[str] = ()):
        bank = json.loads(Path(bank_path).read_text(encoding="utf-8"))
        self.answers: Dict[str, str] = {}
        self.examples: List[Tuple[str, str]] = []          # (target, cleaned example)
        for sec, item in bank["sections"].items():
            self.answers[f"section:{sec}"] = item["answer"]
            self.examples += [(f"section:{sec}", _clean(e)) for e in item["examples"]]
        for intent, exs in bank["intents"].items():
            self.examples += [(intent, _clean(e)) for e in exs]
        self.strong = {f"section:{k}": [re.compile(p, re.I) for p in v]
                       for k, v in bank.get("strong_phrases", {}).items()}
        # vocabulary for spelling correction: documents + examples + common words
        vocab = set(EXTRA_WORDS)
        for t in list(doc_texts) + [e for _, e in self.examples] + list(self.answers.values()):
            vocab.update(w for w in re.findall(r"[a-z]+", t.lower()) if len(w) > 2)
        self.vocab = sorted(vocab)
        self.vocab_set = set(vocab)
        # TF-IDF over character 3-grams and over words
        self._cg = [_ngrams(e) for _, e in self.examples]
        self._wd = [Counter(tokenize(e)) for _, e in self.examples]
        n = len(self.examples)
        self._idf_c = self._idf(self._cg, n)
        self._idf_w = self._idf(self._wd, n)
        self._vc = [self._vec(c, self._idf_c) for c in self._cg]
        self._vw = [self._vec(c, self._idf_w) for c in self._wd]

    @staticmethod
    def _idf(counts: List[Counter], n: int) -> Dict[str, float]:
        df = Counter(k for c in counts for k in c)
        return {k: math.log((n + 1) / (v + 0.5)) + 1 for k, v in df.items()}

    @staticmethod
    def _vec(c: Counter, idf: Dict[str, float]) -> Dict[str, float]:
        v = {k: (1 + math.log(x)) * idf.get(k, math.log(len(idf) + 1) + 1) for k, x in c.items()}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {k: x / norm for k, x in v.items()}

    @staticmethod
    def _cos(a: Dict[str, float], b: Dict[str, float]) -> float:
        if len(a) > len(b):
            a, b = b, a
        return sum(x * b.get(k, 0.0) for k, x in a.items())

    # ------------------------------------------------------------------ public
    def correct(self, text: str) -> str:
        """Fix spelling word by word, keeping numbers, IDs and the original case of untouched words."""
        out = []
        for tok in re.split(r"(\s+)", text):
            low = tok.lower().strip(".,!?;:")
            if not low or tok.isspace() or any(ch.isdigit() for ch in low) or not low.isalpha():
                out.append(tok)
                continue
            fixed = SHORT_FORMS.get(low, low)
            if fixed == low and len(low) >= 4 and not self._known(low):
                cand = get_close_matches(low, self.vocab, n=1, cutoff=0.8 if len(low) < 7 else 0.75)
                fixed = cand[0] if cand else low
            out.append(tok if fixed == low else tok.replace(tok.strip(".,!?;:"), fixed))
        return "".join(out)

    def _known(self, w: str) -> bool:
        """A real word (or a normal form of one) is never 'corrected'."""
        if w in self.vocab_set or w in COMMON_WORDS or w in STOP:
            return True
        for suf, add in (("s", ""), ("es", ""), ("ed", ""), ("ed", "e"), ("ing", ""), ("ing", "e"), ("ly", ""),
                         ("est", ""), ("er", ""), ("ies", "y"), ("ied", "y")):
            if w.endswith(suf) and len(w) - len(suf) >= 3:
                base = w[: -len(suf)] + add
                if base in self.vocab_set or base in COMMON_WORDS:
                    return True
        return False

    def match(self, question: str, top: int = 5) -> List[Tuple[str, float, str]]:
        """Best targets for a question: (target, score 0-1, the example it matched)."""
        q = _clean(question)
        qc = self._vec(_ngrams(q), self._idf_c)
        qw = self._vec(Counter(tokenize(q)), self._idf_w)
        best: Dict[str, Tuple[float, str]] = {}
        for (target, ex), vc, vw in zip(self.examples, self._vc, self._vw):
            s = 0.55 * self._cos(qc, vc) + 0.45 * self._cos(qw, vw)
            if s > best.get(target, (0.0, ""))[0]:
                best[target] = (s, ex)
        ranked = sorted(((t, s, e) for t, (s, e) in best.items()), key=lambda r: -r[1])
        return ranked[:top]

    def boosts(self, question: str) -> Dict[str, float]:
        """Sections whose strong phrases appear in the question ("diverted" -> 2.5)."""
        q = _clean(question)
        return {t: 0.35 for t, pats in self.strong.items() if any(p.search(q) for p in pats)}

    def answer(self, target: str) -> str:
        return self.answers.get(target, "")
