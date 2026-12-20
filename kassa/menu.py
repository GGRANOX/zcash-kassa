"""Menu priced in tenge, and the KZT -> ZEC quote."""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import ROUND_UP, Decimal
from pathlib import Path

from .rpc import ZAT

DEFAULT_MENU = Path(__file__).resolve().parent / "menu.json"


@dataclass(frozen=True)
class Item:
    sku: str
    name: str
    price_kzt: int
    aliases: tuple[str, ...]


class Menu:
    def __init__(self, items: list[Item], cafe: str = "Café"):
        self.items = {i.sku: i for i in items}
        self.cafe = cafe

    @classmethod
    def load(cls, path: Path = DEFAULT_MENU) -> "Menu":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        items = [Item(i["sku"], i["name"], int(i["price_kzt"]), tuple(i.get("aliases", []))) for i in data["items"]]
        return cls(items, data.get("cafe", "Café"))

    def cart(self, lines: list[dict]) -> list[dict]:
        """Validate [{sku, qty}] against the menu; returns priced lines. Raises ValueError on anything unknown."""
        out = []
        for line in lines:
            sku = str(line.get("sku", "")).strip().lower()
            if sku not in self.items:
                raise ValueError(f"not on the menu: {sku!r}")
            qty = int(line.get("qty", 1))
            if not 1 <= qty <= 20:
                raise ValueError(f"bad quantity {qty} for {sku}")
            item = self.items[sku]
            out.append({"sku": sku, "name": item.name, "qty": qty, "price_kzt": item.price_kzt})
        if not out:
            raise ValueError("empty order")
        return out


def total_kzt(cart: list[dict]) -> int:
    return sum(line["qty"] * line["price_kzt"] for line in cart)


def kzt_to_zat(kzt: int, rate_kzt_per_zec: Decimal) -> int:
    """Price in zatoshis, rounded up to the next 1000 zat so the café never undercharges."""
    zat = (Decimal(kzt) / Decimal(rate_kzt_per_zec) * ZAT).to_integral_value(rounding=ROUND_UP)
    return int(-(-int(zat) // 1000) * 1000)
