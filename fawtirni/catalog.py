"""Product catalog lookup with Arabic normalisation and dialect aliases."""
import csv
import re
from dataclasses import dataclass, asdict
from difflib import SequenceMatcher

from . import config

_TASHKEEL = re.compile(r"[ؗ-ًؚ-ْـ]")
SIZE_WORDS = {"سمول": "s", "صغير": "s", "ميديوم": "m", "وسط": "m", "لارج": "l", "كبير": "l", "اكس": "xl"}


def normalize(text: str) -> str:
    """Make Arabic text comparable: drop diacritics/tatweel, unify alef, ta marbuta, ya."""
    t = _TASHKEEL.sub("", text or "").strip().lower()
    t = re.sub("[إأآا]", "ا", t)
    t = t.replace("ة", "ه").replace("ى", "ي").replace("ؤ", "و").replace("ئ", "ي")
    t = re.sub(r"\s+", " ", t)
    return t


def stem(word: str) -> str:
    """Very light Arabic stemmer for matching dual/plural forms: قبعتين، قبعات، قبعة -> قبع."""
    w = word
    if w.startswith("ال") and len(w) > 4:
        w = w[2:]
    for suf in ("تين", "ين", "ات", "ه"):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            return w[: -len(suf)]
    return w


@dataclass
class Product:
    sku: str
    type: str
    name: str
    aliases: list
    size: str
    color: str
    price_jod: float
    tax_rate: float

    def public(self) -> dict:
        d = asdict(self)
        d.pop("aliases")
        return d


def product_from_row(r: dict) -> Product:
    aliases = r.get("aliases") or ""
    if isinstance(aliases, str):
        aliases = [a.strip() for a in aliases.replace("،", "|").replace(",", "|").split("|") if a.strip()]
    return Product(sku=str(r["sku"]).strip(), type=str(r.get("type") or "").strip(), name=str(r["name"]).strip(),
                   aliases=aliases, size=str(r.get("size") or "").strip(), color=str(r.get("color") or "").strip(),
                   price_jod=float(r["price_jod"]), tax_rate=float(r.get("tax_rate") or 0.16))


def read_csv_rows(path=None) -> list[dict]:
    path = path or config.DATA_DIR / "catalog.csv"
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


class Catalog:
    def __init__(self, path=None, rows=None):
        """Default: the CSV catalog. rows=[dict] builds a catalog from a shop's own products table."""
        if rows is None:
            rows = read_csv_rows(path)
        self.products: list[Product] = [product_from_row(r) for r in rows]
        self.by_sku = {p.sku: p for p in self.products}

    def get(self, sku: str):
        return self.by_sku.get(sku)

    def _score(self, p: Product, q: str) -> float:
        terms = [normalize(p.name)] + [normalize(a) for a in p.aliases]
        best = 0.0
        q_stems = {stem(w) for w in q.split() if len(stem(w)) >= 3}
        for term in terms:
            if term and term in q:
                best = max(best, 1.0 + len(term) / 100)  # longer exact match wins
            else:
                for word in q.split():
                    best = max(best, SequenceMatcher(None, term, word).ratio())
                # word-level match on light stems: "قبعتين" finds "قبعة صوف", "حذاء" finds "حذاء رياضي"
                if any(stem(tw) in q_stems for tw in term.split() if len(stem(tw)) >= 3):
                    best = max(best, 0.95)
        bonus = 0.0
        if normalize(p.color) in q:
            bonus += 0.05
        words = q.split()
        sizes_in_q = {SIZE_WORDS.get(w, w) for w in words}
        if "اكس لارج" in q or "اكسترا لارج" in q:
            sizes_in_q.add("xl")
        if p.size.lower() in sizes_in_q:
            bonus += 0.05
        return best + bonus

    def search(self, query: str, limit: int = 5) -> list[dict]:
        """Return the best matching products. One row per product type unless colour/size given."""
        q = normalize(query)
        scored = sorted(((self._score(p, q), p) for p in self.products), key=lambda x: -x[0])
        results, seen_types = [], {}
        for score, p in scored:
            if score < 0.6:
                break
            # keep at most 2 variants per type so different types show up too
            if seen_types.get(p.type, 0) >= 2:
                continue
            seen_types[p.type] = seen_types.get(p.type, 0) + 1
            item = p.public()
            item["match_score"] = round(score, 2)
            results.append(item)
            if len(results) >= limit:
                break
        return results
