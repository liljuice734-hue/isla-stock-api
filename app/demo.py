"""Invented products, people and orders for the demo and the tests."""

from sqlalchemy import insert

from app import security as s
from app.db import keys, people, products
from app.service import change_status, mark_paid, move_stock, place_order

GOODS = [  # sku, name, category, kwacha, stock, reorder at, description
    ("LAMP-01", "Solar Desk Lamp", "Home", 185, 24, 6, "Charges in daylight. Three brightness levels."),
    ("BTL-750", "Steel Water Bottle, 750 ml", "Outdoors", 140, 40, 10, "Keeps water cold for a day. Fits a bicycle holder."),
    ("BAG-CHI", "Chitenge Tote Bag", "Bags", 95, 18, 8, "Cotton, lined, with one inside pocket."),
    ("BAG-DAY", "Canvas Day Bag", "Bags", 320, 7, 5, "Holds a 15-inch laptop. Water-resistant base."),
    ("MUG-CLY", "Clay Mug", "Kitchen", 65, 52, 12, "Glazed by hand, so each one differs a little."),
    ("BRD-MUK", "Mukwa Chopping Board", "Kitchen", 210, 5, 6, "One piece of oiled hardwood, 35 by 24 cm."),
    ("NTB-A5", "Recycled Notebook, A5", "Stationery", 38, 90, 25, "120 lined pages with a soft cover."),
    ("PEN-SET", "Pen Set, 6 colours", "Stationery", 45, 3, 15, "Fine tips that do not bleed through."),
    ("BLK-FLC", "Fleece Blanket", "Home", 260, 14, 5, "150 by 200 cm. Machine washable."),
    ("RAD-WND", "Wind-up Radio", "Outdoors", 390, 0, 3, "FM radio and torch. Also charges by USB."),
    ("SPC-TIN", "Spice Tin, 7 pots", "Kitchen", 175, 11, 4, "Empty steel pots with one spoon."),
    ("HAT-SUN", "Wide Sun Hat", "Outdoors", 120, 21, 6, "Woven grass with a chin cord."),
]
BUYERS = [("Natasha Zulu", "+260 000 000 201", "5 Station Road, Kitwe"), ("Joseph Tembo", "+260 000 000 202", "House 12, Mpatamatu, Luanshya"),
          ("Mutinta Phiri", "+260 000 000 203", "22 Acacia Street, Lusaka"), ("Chola Banda", "+260 000 000 204", "Plot 8, Riverside, Kitwe")]


def fill(engine, password: str) -> str:
    """Fill an empty database. Gives back an app key for the demo shop."""
    secret, stored = s.new_secret("app")
    hidden = s.hash_password(password)
    with engine.begin() as c:
        c.execute(insert(people), [
            {"email": f"{role}@stock.example", "name": name, "role": role, "password": hidden, "active": True}
            for role, name in (("admin", "Demo Admin"), ("staff", "Demo Staff"), ("viewer", "Demo Viewer"))])
        shop = c.execute(insert(keys).values(name="Demo shop", secret=stored, active=True, created=s.now()).returning(keys.c.id)).scalar()
        for sku, name, category, price, stock, reorder, about in GOODS:
            row = c.execute(insert(products).values(sku=sku, name=name, category=category, price=price * 100, stock=0,
                            reorder_at=reorder, description=about, active=True).returning(products.c.id)).scalar()
            if stock:
                move_stock(c, row, stock + (4 if sku in ("MUG-CLY", "NTB-A5", "LAMP-01") else 0), "delivery", "Demo Admin", "Opening stock")
    steps = [((("MUG-CLY", 4), ("NTB-A5", 2)), ("packed", "sent", "delivered"), True), ((("LAMP-01", 1),), ("packed", "sent"), True),
             ((("NTB-A5", 2), ("LAMP-01", 1)), ("packed",), False), ((("LAMP-01", 2),), (), False)]
    for (name, phone, address), (wanted, moves, paid) in zip(BUYERS, steps, strict=True):
        code = place_order(engine, {"customer": name, "phone": phone, "address": address, "note": "", "payment": "mobile_money" if paid else "on_delivery",
                           "lines": [{"sku": k, "quantity": n} for k, n in wanted]}, f"app:{shop}", "Demo shop", None)[0]["code"]
        if paid:
            mark_paid(engine, code, "Demo Staff")
        for status in moves:
            change_status(engine, code, status, "Demo Staff")
    return secret
