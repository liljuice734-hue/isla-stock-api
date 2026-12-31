from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.db import movements, products, sessions
from conftest import PASSWORD


def order(*lines, **more):
    return {"customer": "Test Buyer", "phone": "097 000 0060", "address": "Plot 1", "lines": [{"sku": k, "quantity": n} for k, n in lines], **more}


def stock(api, sku):
    return api.get(f"/v1/products/{sku}", headers=api.app_key).json()["stock"]


def code_of(answer):
    return answer.json()["error"]["code"]


# --- stock and orders

def test_an_order_takes_stock_and_a_cancel_returns_it(api):
    placed = api.post("/v1/orders", json=order(("BAG-DAY", 2), ("MUG-CLY", 1)), headers=api.app_key)
    assert placed.status_code == 201
    body = placed.json()
    assert (body["status"], body["total"], stock(api, "BAG-DAY")) == ("placed", "705.00", 5)
    cancelled = api.post(f"/v1/orders/{body['code']}/status", json={"status": "cancelled"}, headers=api.app_key)
    assert cancelled.json()["status"] == "cancelled" and stock(api, "BAG-DAY") == 7
    again = api.post(f"/v1/orders/{body['code']}/status", json={"status": "cancelled"}, headers=api.app_key)
    assert again.status_code == 409 and stock(api, "BAG-DAY") == 7


def test_all_or_nothing(api):
    answer = api.post("/v1/orders", json=order(("MUG-CLY", 1), ("PEN-SET", 4)), headers=api.app_key)
    assert answer.status_code == 409 and answer.json()["error"]["left"] == 3
    assert stock(api, "MUG-CLY") == 52
    assert api.get("/v1/orders?search=Test Buyer", headers=api.app_key).json()["total"] == 0


def test_the_same_product_on_two_lines_is_added_together(api):
    assert code_of(api.post("/v1/orders", json=order(("PEN-SET", 2), ("pen-set", 2)), headers=api.app_key)) == "not_enough_stock"


def test_forty_orders_at_once_cannot_oversell(api):
    with ThreadPoolExecutor(20) as pool:
        answers = list(pool.map(lambda _: api.post("/v1/orders", json=order(("BRD-MUK", 1)), headers=api.app_key).status_code, range(40)))
    assert sorted(set(answers)) == [201, 409] and answers.count(201) == 5
    assert stock(api, "BRD-MUK") == 0


def test_large_orders_in_opposite_directions_do_not_block_each_other(api):
    both = [order(("NTB-A5", 1), ("HAT-SUN", 1)), order(("HAT-SUN", 1), ("NTB-A5", 1))]
    with ThreadPoolExecutor(10) as pool:
        answers = list(pool.map(lambda n: api.post("/v1/orders", json=both[n % 2], headers=api.app_key).status_code, range(20)))
    assert answers == [201] * 20 and stock(api, "HAT-SUN") == 1


def test_sending_an_order_again_does_not_repeat_it(api):
    headers = api.app_key | {"Idempotency-Key": "basket-0001"}
    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(lambda _: api.post("/v1/orders", json=order(("BAG-DAY", 1)), headers=headers), range(8)))
    assert sorted(a.status_code for a in answers) == [200] * 7 + [201]
    assert len({a.json()["code"] for a in answers}) == 1 and stock(api, "BAG-DAY") == 6
    other = api.post("/v1/orders", json=order(("BAG-DAY", 2)), headers=headers)
    assert (other.status_code, code_of(other)) == (422, "key_reused")


def test_a_refused_order_can_be_tried_again_with_the_same_key(api):
    headers, body = api.app_key | {"Idempotency-Key": "basket-0002"}, order(("RAD-WND", 1))
    assert api.post("/v1/orders", json=body, headers=headers).status_code == 409
    api.post("/v1/products/RAD-WND/movements", json={"change": 5, "kind": "delivery"}, headers=api.role("staff"))
    assert api.post("/v1/orders", json=body, headers=headers).status_code == 201


def test_a_changed_price_is_not_charged_silently(api):
    admin = api.role("admin")
    assert api.patch("/v1/products/MUG-CLY", json={"price": "70.50"}, headers=admin).json()["price"] == "70.50"
    old = api.post("/v1/orders", json=order(("MUG-CLY", 2), expected_total="130.00"), headers=api.app_key)
    assert old.json()["error"]["total"] == "141.00" and stock(api, "MUG-CLY") == 52
    assert api.post("/v1/orders", json=order(("MUG-CLY", 2), expected_total="141"), headers=api.app_key).status_code == 201


def test_the_order_keeps_the_price_it_was_placed_at(api):
    code = api.post("/v1/orders", json=order(("MUG-CLY", 1)), headers=api.app_key).json()["code"]
    api.patch("/v1/products/MUG-CLY", json={"price": "99", "name": "New name"}, headers=api.role("admin"))
    line = api.get(f"/v1/orders/{code}", headers=api.app_key).json()["lines"][0]
    assert (line["price"], line["name"]) == ("65.00", "Clay Mug")


def test_an_order_moves_one_step_at_a_time(api):
    staff = api.role("staff")
    code = api.post("/v1/orders", json=order(("MUG-CLY", 1)), headers=api.app_key).json()["code"]

    def move(status, who=staff):
        return api.post(f"/v1/orders/{code}/status", json={"status": status}, headers=who).status_code

    assert move("delivered") == 409
    assert move("packed", api.app_key) == 403
    assert move("packed") == 200
    assert move("cancelled", api.app_key) == 409  # too late for the shop, not for staff
    assert [move("sent"), move("cancelled"), move("delivered"), move("packed")] == [200, 409, 200, 409]
    assert api.post(f"/v1/orders/{code}/paid", headers=staff).json()["paid"] is True
    assert api.post(f"/v1/orders/{code}/paid", headers=staff).status_code == 409
    body = api.get(f"/v1/orders/{code}", headers=staff).json()
    assert [h["what"] for h in body["history"]] == ["placed", "packed", "sent", "delivered", "paid"] and body["next"] == []


def test_two_people_cannot_do_the_same_step(api):
    staff = api.role("staff")
    code = api.post("/v1/orders", json=order(("BAG-DAY", 3)), headers=api.app_key).json()["code"]
    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(lambda _: api.post(f"/v1/orders/{code}/status", json={"status": "cancelled"}, headers=staff).status_code, range(8)))
    assert answers.count(200) == 1 and stock(api, "BAG-DAY") == 7


def test_every_stock_count_equals_its_movements(api):
    api.post("/v1/orders", json=order(("NTB-A5", 3), ("LAMP-01", 1)), headers=api.app_key)
    with api.app.state.engine.connect() as c:
        rows = c.execute(select(products.c.sku, products.c.stock, func.coalesce(func.sum(movements.c.change), 0))
                         .outerjoin(movements).group_by(products.c.id, products.c.sku, products.c.stock)).all()
    assert len(rows) == 12 and all(kept == added for _, kept, added in rows)


def test_receiving_and_correcting_stock(api):
    staff, url = api.role("staff"), "/v1/products/PEN-SET/movements"
    assert api.post(url, json={"change": 20, "kind": "delivery", "note": "Invoice 7"}, headers=staff).json()["stock"] == 23
    assert api.post(url, json={"change": -24, "kind": "correction"}, headers=staff).status_code == 409
    assert api.post(url, json={"change": -1, "kind": "delivery"}, headers=staff).status_code == 422
    assert api.post(url, json={"change": -1, "kind": "correction", "note": "Broken"}, headers=staff).status_code == 201
    first = api.get(url, headers=staff).json()["items"][0]
    assert (first["change"], first["stock"], first["note"], first["who"]) == (-1, 22, "Broken", "Demo Staff")


def test_the_database_itself_refuses_negative_stock(api):
    with pytest.raises(IntegrityError), api.app.state.engine.begin() as c:
        c.execute(update(products).where(products.c.sku == "PEN-SET").values(stock=-1))


def test_products_can_be_found(api):
    def names(query, who=api.app_key):
        return [p["sku"] for p in api.get("/v1/products" + query, headers=who).json()["items"]]

    assert names("?search=BAG") == ["BAG-DAY", "BAG-CHI"]
    assert names("?search=%25") == [] and names("?search=_") == []  # these are letters here, not wildcards
    assert names("?category=Kitchen&limit=1&offset=1") == ["BRD-MUK"]
    assert names("?low=true", api.role("viewer")) == ["BRD-MUK", "PEN-SET", "RAD-WND"]


def test_products_can_be_added_and_taken_off_sale(api):
    admin = api.role("admin")
    new = {"sku": "cup-1", "name": "Tin Cup", "price": "12.50"}
    assert api.post("/v1/products", json=new, headers=admin).json()["sku"] == "CUP-1"
    assert code_of(api.post("/v1/products", json=new, headers=admin)) == "already_exists"
    api.patch("/v1/products/CUP-1", json={"active": False}, headers=admin)
    assert api.get("/v1/products/CUP-1", headers=api.app_key).status_code == 404
    assert api.get("/v1/products/CUP-1", headers=admin).status_code == 200
    assert code_of(api.post("/v1/orders", json=order(("CUP-1", 1)), headers=api.app_key)) == "not_for_sale"


def test_sales_report_leaves_out_cancelled_orders(api):
    before = api.get("/v1/reports/sales", headers=api.role("viewer")).json()
    code = api.post("/v1/orders", json=order(("BLK-FLC", 9)), headers=api.app_key).json()["code"]
    viewer = api.role("viewer")
    during = api.get("/v1/reports/sales", headers=viewer).json()
    assert during["orders"] == before["orders"] + 1 and during["best_sellers"][0]["sku"] == "BLK-FLC"
    api.post(f"/v1/orders/{code}/status", json={"status": "cancelled"}, headers=api.app_key)
    assert api.get("/v1/reports/sales", headers=viewer).json() == before


# --- who may do what

def test_nothing_is_open_without_a_key(api):
    openings = {"/health", "/v1/sign-in"}
    for path, methods in api.get("/openapi.json").json()["paths"].items():
        for method in methods:
            if path not in openings:
                url = path.format(sku="LAMP-01", code="X", person_id=1, key_id=1)
                assert api.request(method.upper(), url, json={}).status_code == 401, (method, path)
    assert api.get("/v1/products", headers={"Authorization": "Bearer wrong"}).status_code == 401


@pytest.mark.parametrize("method,path,body,allowed", [
    ("GET", "/v1/products/MUG-CLY/movements", None, {"viewer", "staff", "admin"}),
    ("POST", "/v1/products/MUG-CLY/movements", {"change": 1, "kind": "delivery"}, {"staff", "admin"}),
    ("PATCH", "/v1/products/MUG-CLY", {"reorder_at": 3}, {"admin"}),
    ("POST", "/v1/orders", order(("MUG-CLY", 1)), {"app", "staff", "admin"}),
    ("GET", "/v1/reports/sales", None, {"viewer", "staff", "admin"}),
    ("GET", "/v1/people", None, {"admin"}),
    ("GET", "/v1/keys", None, {"admin"}),
])
def test_roles(api, method, path, body, allowed):
    callers = {"app": api.app_key, **{role: api.role(role) for role in ("viewer", "staff", "admin")}}
    for name, headers in callers.items():
        status = api.request(method, path, json=body, headers=headers).status_code
        assert (status < 300) == (name in allowed) and status in (200, 201, 403), (name, status)


def test_an_app_cannot_see_another_apps_orders(api):
    admin = api.role("admin")
    made = api.post("/v1/keys", json={"name": "Till"}, headers=admin).json()
    till = {"Authorization": f"Bearer {made['key']}"}
    code = api.get("/v1/orders", headers=api.app_key).json()["items"][0]["code"]
    assert api.get("/v1/orders", headers=till).json()["total"] == 0
    assert api.get(f"/v1/orders/{code}", headers=till).status_code == 404
    assert api.post(f"/v1/orders/{code}/status", json={"status": "cancelled"}, headers=till).status_code == 404
    assert "key" not in api.get("/v1/keys", headers=admin).json()[0]
    assert api.delete(f"/v1/keys/{made['id']}", headers=admin).status_code == 204
    assert api.get("/v1/products", headers=till).status_code == 401


def test_wrong_passwords_are_limited(api):
    wrong = {"email": "staff@stock.example", "password": "not this one"}
    assert [api.post("/v1/sign-in", json=wrong).status_code for _ in range(6)] == [401] * 5 + [429]
    assert api.post("/v1/sign-in", json=wrong | {"password": PASSWORD}).status_code == 429
    assert api.role("viewer")
    unknown = api.post("/v1/sign-in", json={"email": "nobody@stock.example", "password": "x"})
    assert (unknown.status_code, code_of(unknown)) == (401, "wrong_details")


def test_sign_ins_end(api):
    admin, staff = api.role("admin"), api.role("staff")
    assert api.post("/v1/sign-out", headers=staff).status_code == 204
    assert api.get("/v1/me", headers=staff).status_code == 401
    staff = api.role("staff")
    person = next(p for p in api.get("/v1/people", headers=admin).json() if p["role"] == "staff")
    api.patch(f"/v1/people/{person['id']}", json={"active": False}, headers=admin)
    assert api.get("/v1/me", headers=staff).status_code == 401
    viewer = api.role("viewer")
    with api.app.state.engine.begin() as c:
        c.execute(update(sessions).values(expires="2020-01-01T00:00:00Z"))
    assert api.get("/v1/me", headers=viewer).status_code == 401


def test_the_last_admin_stays(api):
    admin = api.role("admin")
    for change in ({"active": False}, {"role": "staff"}):
        assert code_of(api.patch("/v1/people/1", json=change, headers=admin)) == "last_admin"
    new = {"email": "Second@Stock.example", "name": "Second", "role": "admin", "password": "long-enough-1"}
    assert api.post("/v1/people", json=new, headers=admin).json()["email"] == "second@stock.example"
    assert "password" not in api.get("/v1/people", headers=admin).text
    assert api.patch("/v1/people/1", json={"role": "staff"}, headers=admin).status_code == 200


@pytest.mark.parametrize("body", [
    {}, order(), order(("MUG-CLY", 0)), order(("MUG-CLY", 1.5)), order(("MUG-CLY", 1), phone="call me"),
    order(("MUG-CLY", 1), customer=" "), order(("MUG-CLY", 1), discount="50"), order(("MUG-CLY", 1), customer="a\x00b"),
    order(("MUG-CLY", 1), expected_total="1.005"), order(("bad sku!", 1)),
])
def test_bad_orders_are_explained(api, body):
    answer = api.post("/v1/orders", json=body, headers=api.app_key)
    assert answer.status_code == 422 and answer.json()["error"]["fields"][0]["message"]


def test_health_and_unknown_pages(api):
    assert api.get("/health").json()["status"] == "ok"
    assert code_of(api.get("/nothing")) == "not_found"


def test_too_much_stock_is_refused_clearly(api):
    with api.app.state.engine.begin() as c:
        c.execute(update(products).where(products.c.sku == "MUG-CLY").values(stock=1_000_000_000))
    answer = api.post("/v1/products/MUG-CLY/movements", json={"change": 1, "kind": "delivery"}, headers=api.role("staff"))
    assert (answer.status_code, code_of(answer)) == (422, "too_large")
