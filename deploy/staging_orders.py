"""Run only in the internal synthetic Docker network with disposable PostgreSQL."""

import asyncio
import ssl

os_path = "/proof.pem"
tls = ssl.create_default_context(cafile=os_path)
from collections import Counter
import json
import math
import os
import sys
import time
from uuid import uuid4

import django
import requests
from pathlib import Path

if not __debug__ or not Path("/receipt.jpg").is_file():
    sys.exit("Run via the local capacity command only")
os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
django.setup()
from django.conf import settings
from catalog.models import Product, InventoryStock
from orders.models import Order, CheckoutRequest
from payments.models import Payment
from stores.models import Store
from users.models import User
from rest_framework_simplejwt.tokens import AccessToken

db = settings.DATABASES["default"]
if (db["HOST"], db["NAME"]) != ("pg", "shop") or not db["ENGINE"].endswith(
    "postgresql"
):
    sys.exit("Requires private synthetic staging")
url = "https://edge.test:8443"
os.environ["REQUESTS_CA_BUNDLE"] = os_path
headers = {"Host": "edge.test"}
health = requests.get(
    url + "/api/health/", headers=headers, timeout=5, allow_redirects=False
)
assert health.status_code == 200
assert [part.strip().lower() for part in health.headers.get(
    "Strict-Transport-Security", ""
).split(";")] == ["max-age=3600", "includesubdomains", "preload"], "Unexpected HSTS policy"
for root in ("/api/", "/api/billing/"):
    directory = requests.get(url + root, headers=headers, timeout=5, allow_redirects=False)
    assert directory.status_code == 404, "Production API index must be disabled"
catalog = requests.get(
    url + "/api/categories/", headers={**headers, "Accept": "text/html, */*;q=0.8"},
    timeout=5, allow_redirects=False,
)
assert catalog.status_code == 200
assert catalog.headers["Content-Type"].split(";")[0] == "application/json"
print("HTTPS policy and production JSON checks passed", flush=True)
tag = uuid4().hex[:10]
owner = User.objects.create_user(username=tag + "owner", role="SELLER")
store = Store.objects.create(owner=owner, name="Synthetic " + tag)
product = Product.objects.create(
    store=store, name="Tea", price=1000, requires_inventory=True, requires_kitchen=False
)
stock, _ = InventoryStock.objects.update_or_create(
    product=product, defaults={"quantity": 10000}
)
receipt = open("/receipt.jpg", "rb").read()
assert 100000 <= len(receipt) <= 300000
print("receipt bytes", len(receipt), flush=True)


def prepare(user):
    data = dict(
        store=store.pk,
        fulfillment_mode="TAKEAWAY",
        payment_message="TEST-" + user.username,
        items=[
            dict(
                product=product.pk,
                quantity=1,
                selected_options={},
                expected_unit_price="1000.00",
            )
        ],
    )
    h = {
        **headers,
        "Authorization": "Bearer " + str(AccessToken.for_user(user)),
        "Idempotency-Key": str(uuid4()),
        "Connection": "close",
    }
    return requests.Request(
        "POST",
        url + "/api/orders/?confirmation=uuid",
        headers=h,
        data={"order_payload": json.dumps(data)},
        files={"payment_receipt": ("test.jpg", receipt, "image/jpeg")},
    ).prepare()


async def burst(batch):
    start = asyncio.Event()

    async def call(req):
        await start.wait()
        t = time.monotonic()
        w = None
        try:
            async with asyncio.timeout(30):
                r, w = await asyncio.open_connection("edge.test", 8443, ssl=tls)
                w.write(
                    (
                        "POST "
                        + req.path_url
                        + " HTTP/1.1\r\n"
                        + "".join(k + ": " + v + "\r\n" for k, v in req.headers.items())
                        + "\r\n"
                    ).encode()
                )
                w.write(req.body)
                await w.drain()
                head = await r.readuntil(b"\r\n\r\n")
                code = int(head.split()[1])
                body = await r.read()
                return (
                    code,
                    time.monotonic() - t,
                    json.loads(body)["id"] if code in (200, 201) else None,
                )
        except Exception as exc:
            return type(exc).__name__, time.monotonic() - t, None
        finally:
            if w:
                w.close()

    tasks = [asyncio.create_task(call(x)) for x in batch]
    await asyncio.sleep(0)
    start.set()
    return await asyncio.gather(*tasks)


def shop(label, count):
    global store, product
    owner = User.objects.create_user(username=tag + label, role="SELLER")
    store = Store.objects.create(owner=owner, name="Synthetic " + tag + label)
    product = Product.objects.create(
        store=store,
        name="Tea",
        price=1000,
        requires_inventory=True,
        requires_kitchen=False,
    )
    stock, _ = InventoryStock.objects.update_or_create(
        product=product, defaults={"quantity": count}
    )
    return store, product, stock


def verify(store, stock, count, left):
    stock.refresh_from_db()
    orders = Order.objects.filter(store=store)
    assert orders.count() == count and stock.quantity == left
    assert orders.values("customer_id").distinct().count() == count
    assert (
        orders.exclude(payment_receipt="").values("payment_receipt").distinct().count()
        == count
    )
    assert Payment.objects.filter(order__store=store).count() == count
    assert (
        Payment.objects.filter(order__store=store, amount=1000)
        .values("order_id")
        .distinct()
        .count()
        == count
    )
    assert CheckoutRequest.objects.filter(order__store=store).count() == count


def trial(label, requests, expected):
    out = asyncio.run(burst(requests))
    stats = Counter(a[0] for a in out)
    print(label, stats, "max seconds", round(max(a[1] for a in out), 3), flush=True)
    assert stats == expected
    assert all(a[1] < 10 for a in out)
    return out


if sys.argv[1] == "race":
    users = User.objects.bulk_create(
        [User(username=tag + "trial" + str(i)) for i in range(56)]
    )
    store, product, stock = shop("last", 4)
    out = trial(
        "Last 4 items among 16 customers",
        [prepare(u) for u in users[:16]],
        {201: 4, 400: 12},
    )
    verify(store, stock, 4, 0)
    assert {u.pk for u, a in zip(users, out) if a[0] == 201} == set(
        Order.objects.filter(store=store).values_list("customer_id", flat=True)
    )
    stock.quantity = 5
    stock.save(update_fields=["quantity"])
    out = trial(
        "Concurrent identical first submission",
        [prepare(users[16])] * 8,
        {201: 1, 200: 7},
    )
    assert len({a[2] for a in out}) == 1
    verify(store, stock, 5, 4)
    Product.objects.filter(pk=product.pk).update(price=1200)
    trial("Old displayed price", [prepare(users[17])], {400: 1})
    verify(store, stock, 5, 4)
    shops = [shop("shop" + str(i), 12) for i in range(4)]
    batch = []
    for i, u in enumerate(users[18:50]):
        store, product, stock = shops[i % 4]
        batch.append(prepare(u))
    out = trial("Four stores on shared network", batch, {201: 32})
    for i, (store, product, stock) in enumerate(shops):
        verify(store, stock, 8, 4)
        committed = Order.objects.filter(store=store).values_list("customer_id", "public_id")
        assert {buyer: str(key) for buyer, key in committed} == {
            u.pk: a[2] for u, a in zip(users[18 + i : 50 : 4], out[i::4])
        }
    assert (
        requests.get(
            url + "/api/health/", headers=headers, timeout=5, allow_redirects=False
        ).status_code
        == 200
    )
    print("Race tests reconciled and HTTPS health passed", flush=True)

    sys.exit(0)

expected = {}


def batches():
    if sys.argv[1] == "soak":
        start = time.monotonic()
        for tick in range(90):
            deadline = start + tick * 20
            time.sleep(max(0, deadline - time.monotonic()))
            yield (33, 33, 34)[tick % 3]
        time.sleep(max(0, start + 1800 - time.monotonic()))
        print("SOAK FINISHED", round(time.monotonic() - start, 1), flush=True)
    else:
        last = 0
        tokens = 220
        for n in map(int, sys.argv[1].split(",")):
            tokens = min(220, tokens + (time.monotonic() - last) * 4)
            if tokens < n + 8:
                time.sleep((n + 8 - tokens) / 4 + 1)
                tokens = n + 8
            tokens -= n + 2
            last = time.monotonic()
            yield n


for n in batches():
    assert 1 <= n <= 100 or n == 200
    p95_limit = 6.5 if n == 200 else 6
    users = User.objects.bulk_create(
        [User(username=tag + "u" + str(len(expected) + i)) for i in range(n)]
    )
    batch = [prepare(u) for u in users]
    out = asyncio.run(burst(batch))
    times = sorted(a[1] for a in out)
    p95, p99 = [times[math.ceil(n * x) - 1] for x in (0.95, 0.99)]
    print(
        n,
        Counter(a[0] for a in out),
        "p95",
        round(p95, 3),
        "p99",
        round(p99, 3),
        "max",
        round(times[-1], 3),
        flush=True,
    )
    for u, a in zip(users, out):
        if a[2]:
            expected[u.pk] = a[2]
    if n == 10 and out[0][2]:
        proof = url + "/api/orders/" + str(out[0][2]) + "/proof/"
        codes = []
        for x in [None, 1, 0]:
            h = (
                headers
                if x is None
                else {**headers, "Authorization": batch[x].headers["Authorization"]}
            )
            res = requests.get(proof, headers=h, timeout=5, allow_redirects=False)
            codes.append(res.status_code)
        assert (
            codes[0] in (401, 403)
            and codes[1] in (403, 404)
            and codes[2] == 200
            and res.content == receipt
        )
        replay = asyncio.run(burst([batch[0]] * 2))
        assert all(a[0] == 200 and a[2] == out[0][2] for a in replay)
        print("proof and replay pass", codes, flush=True)
    # Check the contents from a separate read-only volume mount.
    files = Order.objects.filter(
        store=store, customer_id__in=[u.pk for u in users]
    ).values_list("payment_receipt", flat=True)
    assert len(files) == n
    for filename in files:
        assert filename.startswith("receipts/") and ".." not in filename
        assert (Path("/proofs") / filename).read_bytes() == receipt
    del batch
    orders = Order.objects.filter(store=store)
    stock.refresh_from_db()
    payments = Payment.objects.filter(order__store=store)
    total = len(expected)
    assert orders.filter(total_amount=1000).count() == total
    assert (
        orders.count() == total
        and {buyer: str(key) for buyer, key in orders.values_list("customer_id", "public_id")} == expected
    )
    assert (
        payments.count() == total
        and payments.filter(amount=1000).values("order_id").distinct().count() == total
    )
    assert (
        stock.quantity == 10000 - total
        and CheckoutRequest.objects.filter(order__store=store).count() == total
    )
    assert (
        orders.exclude(payment_receipt="").values("payment_receipt").distinct().count()
        == total
    )
    print("reconciled", total, "remaining", stock.quantity, flush=True)
    if any(a[0] != 201 for a in out) or p95 > p95_limit or p99 >= 10:
        sys.exit(f"Stopped at {n} orders. Require all 201 responses, p95 <= {p95_limit}s and p99 < 10s")
    assert (
        requests.get(
            url + "/api/health/", headers=headers, timeout=5, allow_redirects=False
        ).status_code
        == 200
    )
    if sys.argv[1] != "soak":
        time.sleep(3)
    else:
        print("rolling", total, "at", int(time.monotonic()), flush=True)

proofs = list(
    Order.objects.filter(store=store).values_list("payment_receipt", flat=True)
)
assert len(proofs) == len(expected) and all(
    (Path("/proofs") / name).read_bytes() == receipt for name in proofs
)
print("Full receipt byte verification", len(proofs), flush=True)
