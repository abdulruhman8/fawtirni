"""Generate the synthetic clothing-shop catalog used by Fawtirni.

All data is synthetic (made up by the team). No real shop, customer or price list is used.
Run:  python scripts/generate_data.py
"""
import csv
import random
from pathlib import Path

random.seed(7)
ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "catalog.csv"

# type_key, Arabic name, aliases (dialect + plurals), base price JOD (tax inclusive), sizes, colors
TYPES = [
    ("jeans", "بنطلون جينز", "بنطلون|بنطلونات|بناطيل|جينز|جينزات|بنطرون", 15, ["30", "32", "34", "36"], ["أزرق", "أسود"]),
    ("trousers", "بنطلون قماش", "بنطلون قماش|بناطيل قماش|بنطلون رسمي", 18, ["30", "32", "34", "36"], ["كحلي", "رمادي"]),
    ("blouse", "بلوزة", "بلوزة|بلايز|بلوزات|بلوزه", 9, ["S", "M", "L", "XL"], ["أبيض", "زهري", "أسود"]),
    ("shirt", "قميص", "قميص|قمصان|قميص رسمي", 12, ["S", "M", "L", "XL"], ["أبيض", "أزرق فاتح"]),
    ("tshirt", "تيشيرت", "تيشيرت|تيشيرتات|تي شيرت|بلوزة نص كم", 7, ["S", "M", "L", "XL"], ["أبيض", "أسود", "رمادي"]),
    ("jacket", "جاكيت", "جاكيت|جاكيتات|جكيت|جاكيته", 30, ["M", "L", "XL"], ["أسود", "بني"]),
    ("coat", "معطف شتوي", "معطف|معاطف|كبوت|بالطو", 45, ["M", "L", "XL"], ["أسود", "كاميل"]),
    ("sweater", "كنزة صوف", "كنزة|كنزات|بلوفر|كنزه", 14, ["S", "M", "L", "XL"], ["رمادي", "خمري", "كحلي"]),
    ("dress", "فستان", "فستان|فساتين|فستان سهرة", 25, ["S", "M", "L"], ["أسود", "أحمر", "زيتي"]),
    ("abaya", "عباية", "عباية|عبايات|عبايه", 28, ["52", "54", "56"], ["أسود"]),
    ("tracksuit", "ترنج رياضي", "ترنج|ترنجات|بدلة رياضة|طقم رياضة", 22, ["M", "L", "XL"], ["أسود", "كحلي"]),
    ("pajama", "بيجامة", "بيجامة|بيجامات|بجامة", 11, ["M", "L", "XL"], ["زهري", "أزرق"]),
    ("socks", "جوارب (3 أزواج)", "جوارب|كلسات|كلسات قطن", 3, ["حجم واحد"], ["مشكل"]),
    ("belt", "حزام جلد", "حزام|حزامات|قشاط", 6, ["حجم واحد"], ["أسود", "بني"]),
    ("shawl", "شال", "شال|شالات|لفحة|لفحات", 5, ["حجم واحد"], ["بيج", "أسود", "زهري"]),
    ("sneakers", "حذاء رياضي", "حذاء رياضي|بوط|بواط|سبورت|كندرة رياضة", 35, ["40", "42", "44"], ["أبيض", "أسود"]),
]


def main():
    rows = []
    n = 1
    for key, name, aliases, base, sizes, colors in TYPES:
        price = base  # one price per product type keeps the demo easy to follow
        for color in colors:
            for size in sizes:
                rows.append({
                    "sku": f"SKU-{n:03d}",
                    "type": key,
                    "name": name,
                    "aliases": aliases,
                    "size": size,
                    "color": color,
                    "price_jod": f"{price:.2f}",
                    "tax_rate": "0.16",
                })
                n += 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print(f"wrote {len(rows)} products to {OUT}")


if __name__ == "__main__":
    main()
