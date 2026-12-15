"""Barcodes on photos → exact nutrition from Open Food Facts."""
import asyncio
import io
import logging

import aiohttp

log = logging.getLogger("barcode")

OFF_URL = "https://world.openfoodfacts.org/api/v2/product/{code}"
FIELDS = "product_name,product_name_ru,brands,quantity,serving_size,nutriments"
UA = "kcal-bot/1.0 (+https://github.com/Floduat/kcal-bot)"
FOOD_FORMATS = ("EAN13", "EAN8", "UPCA", "UPCE")


def _decode(image: bytes) -> list[str]:
    import zxingcpp
    from PIL import Image

    img = Image.open(io.BytesIO(image))
    img.thumbnail((2000, 2000))
    codes = []
    for r in zxingcpp.read_barcodes(img):
        fmt = str(r.format).split(".")[-1].upper().replace("_", "").replace("-", "")
        if any(f in fmt for f in FOOD_FORMATS) and r.text.isdigit():
            codes.append(r.text)
    return list(dict.fromkeys(codes))


async def decode(image: bytes) -> list[str]:
    try:
        return await asyncio.to_thread(_decode, image)
    except Exception:
        log.exception("barcode decode failed")
        return []


async def lookup(code: str) -> dict | None:
    try:
        async with aiohttp.ClientSession(headers={"User-Agent": UA}) as s:
            async with s.get(OFF_URL.format(code=code), params={"fields": FIELDS},
                             timeout=aiohttp.ClientTimeout(total=10)) as r:
                if r.status != 200:
                    return None
                data = await r.json(content_type=None)
    except Exception:
        log.exception("OFF lookup failed for %s", code)
        return None
    p = data.get("product") if data.get("status") == 1 else None
    if not p:
        return None
    n = p.get("nutriments") or {}

    def g(key: str) -> float | None:
        try:
            return round(float(n[f"{key}_100g"]), 1)
        except (KeyError, TypeError, ValueError):
            return None

    kcal = g("energy-kcal")
    if kcal is None and g("energy") is not None:
        kcal = round(g("energy") / 4.184, 1)
    return {
        "barcode": code,
        "name": p.get("product_name_ru") or p.get("product_name") or "",
        "brand": p.get("brands") or "",
        "package": p.get("quantity") or "",
        "serving": p.get("serving_size") or "",
        "per_100g": {"kcal": kcal, "protein": g("proteins"), "fat": g("fat"),
                     "carbs": g("carbohydrates")},
    }


async def describe(images: list[bytes]) -> str:
    """Text block for Claude with exact data for every barcode found on the photos."""
    lines = []
    for img in images:
        for code in await decode(img):
            info = await lookup(code)
            if info and info["per_100g"]["kcal"] is not None:
                lines.append(
                    "Штрихкод {barcode}: {name} {brand}, упаковка {package}, порция {serving}. "
                    "На 100 г: {k} ккал, Б {p}, Ж {f}, У {c}.".format(
                        **info, k=info["per_100g"]["kcal"], p=info["per_100g"]["protein"],
                        f=info["per_100g"]["fat"], c=info["per_100g"]["carbs"]))
            else:
                lines.append(f"Штрихкод {code}: в базе Open Food Facts не найден.")
    if not lines:
        return ""
    return ("Данные по штрихкоду из Open Food Facts (точнее оценки по фото, используй их; "
            "если вес не назван, бери упаковку или порцию):\n" + "\n".join(lines))
