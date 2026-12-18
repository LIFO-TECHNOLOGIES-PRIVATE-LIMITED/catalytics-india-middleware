"""
End-to-end functional test for CO Middleware + Tally + Catalytics.

Exercises every dashboard capability against the LIVE running dashboard
(localhost:8787) and Tally (localhost:9000):

  - Connectivity (Tally / Catalytics / local DB) via /api/diagnostics
  - Data tabs           (customers / products / invoices list endpoints)
  - View details        (customer / product / invoice detail endpoints)
  - Multiple delivery addresses on a customer
  - DB browser          (meta / rows / query / query-write-rejected)
  - Full Fetch + Sync   (customers / products / DCs)
  - Per-row Refetch + Resync (one of each)

Usage:  py test_e2e.py            (full run, includes fetch/sync side-effects)
        py test_e2e.py --no-write (skip fetch/sync/refetch/resync triggers)

Exit code 0 if all tests pass, 1 otherwise.
"""
import sys
import json
import requests

BASE = "http://localhost:8787"
TALLY = "http://localhost:9000/"
TIMEOUT = 180

RESULTS = []  # (name, ok, detail)


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  — {detail}" if detail else ""))
    return ok


def get(path, **kw):
    return requests.get(BASE + path, timeout=TIMEOUT, **kw)


def post(path, **kw):
    return requests.post(BASE + path, timeout=TIMEOUT, **kw)


def section(title):
    print("\n" + "=" * 62 + f"\n  {title}\n" + "=" * 62)


def main():
    write = "--no-write" not in sys.argv

    # ---- 1. Connectivity ----------------------------------------------
    section("1. CONNECTIVITY")
    try:
        r = requests.get(TALLY, timeout=10)
        check("Tally reachable (localhost:9000)", r.status_code == 200, f"HTTP {r.status_code}")
    except Exception as e:
        check("Tally reachable (localhost:9000)", False, str(e))

    try:
        r = get("/")
        check("Dashboard reachable (localhost:8787)", r.status_code == 200, f"HTTP {r.status_code}")
    except Exception as e:
        check("Dashboard reachable (localhost:8787)", False, str(e))
        print("\nDashboard not reachable — aborting.")
        return summarize()

    try:
        d = get("/api/diagnostics").json()
        check("Diagnostics: Tally connected", d.get("tally", {}).get("connected") is True,
              str(d.get("tally", {}).get("company")))
        check("Diagnostics: Catalytics connected", d.get("catalytics", {}).get("connected") is True,
              str(d.get("catalytics", {}).get("url")))
        check("Diagnostics: local DB exists", d.get("database", {}).get("exists") is True,
              f"{d.get('database', {}).get('size_mb')} MB")
    except Exception as e:
        check("Diagnostics endpoint", False, str(e))

    # ---- 2. Data tab endpoints ----------------------------------------
    section("2. DATA TABS (list endpoints)")
    cust_id = prod_id = inv_id = None
    try:
        c = get("/api/data/customers").json()
        rows = c.get("customers", [])
        check("Customers list returns rows", len(rows) > 0, f"{len(rows)} customers")
        check("Customer row has required fields",
              all(k in rows[0] for k in ("id", "name", "is_synced")) if rows else False)
        cust_id = rows[0]["id"] if rows else None
    except Exception as e:
        check("Customers list endpoint", False, str(e))

    try:
        p = get("/api/data/products").json()
        rows = p.get("products", [])
        check("Products list returns rows", len(rows) > 0, f"{len(rows)} products")
        prod_id = rows[0]["id"] if rows else None
    except Exception as e:
        check("Products list endpoint", False, str(e))

    try:
        i = get("/api/data/invoices").json()
        rows = i.get("invoices", [])
        check("Invoices/DCs list returns rows", len(rows) > 0, f"{len(rows)} DCs")
        check("DC row exposes total_quantity (Quantity column)",
              bool(rows) and "total_quantity" in rows[0],
              f"e.g. qty={rows[0].get('total_quantity')}" if rows else "")
        inv_id = rows[0]["id"] if rows else None
    except Exception as e:
        check("Invoices list endpoint", False, str(e))

    # ---- 3. View details ----------------------------------------------
    section("3. VIEW DETAILS (detail endpoints)")
    if cust_id:
        try:
            r = get(f"/api/customers/{cust_id}/detail")
            j = r.json()
            check("Customer detail returns 200 + object", r.status_code == 200 and "customer" in j)
            check("Customer detail has delivery_addresses list",
                  isinstance(j.get("customer", {}).get("delivery_addresses"), list))
        except Exception as e:
            check("Customer detail endpoint", False, str(e))

    # Multiple-delivery-address check (SIVA WELD TECH has 3)
    try:
        c = get("/api/data/customers").json().get("customers", [])
        multi = next((x for x in c if x.get("name") == "SIVA WELD TECH"), None)
        if multi:
            det = get(f"/api/customers/{multi['id']}/detail").json()["customer"]
            n = len(det.get("delivery_addresses", []))
            check("Multiple delivery addresses fetched (SIVA WELD TECH)", n >= 2, f"{n} addresses")
        else:
            check("Multiple delivery addresses fetched (SIVA WELD TECH)", True, "customer absent — skipped")
    except Exception as e:
        check("Multiple delivery address check", False, str(e))

    if prod_id:
        try:
            r = get(f"/api/products/{prod_id}/detail")
            check("Product detail returns 200 + object", r.status_code == 200 and "product" in r.json())
        except Exception as e:
            check("Product detail endpoint", False, str(e))

    if inv_id:
        try:
            r = get(f"/api/invoices/{inv_id}/detail")
            j = r.json().get("invoice", {})
            check("Invoice detail returns 200 + object", r.status_code == 200 and j != {})
            check("Invoice detail has items list + total_quantity",
                  isinstance(j.get("items"), list) and "total_quantity" in j,
                  f"{len(j.get('items', []))} items, qty={j.get('total_quantity')}")
        except Exception as e:
            check("Invoice detail endpoint", False, str(e))

    # ---- 4. DB Browser ------------------------------------------------
    section("4. DB BROWSER (read-only SQLite viewer)")
    try:
        m = get("/api/db/meta").json()
        dbs = m.get("databases", [])
        tables = dbs[0].get("tables", []) if dbs else []
        check("DB meta lists databases + tables", len(dbs) > 0 and len(tables) > 0,
              f"{len(dbs)} db, {len(tables)} tables")
    except Exception as e:
        check("DB meta endpoint", False, str(e))

    try:
        r = get("/api/db/rows", params={"db": "master", "table": "customers", "limit": 5})
        j = r.json()
        check("DB rows returns columns+rows for 'customers'",
              "columns" in j and "rows" in j and j.get("total", 0) >= 0,
              f"{len(j.get('rows', []))} rows of {j.get('total')}")
    except Exception as e:
        check("DB rows endpoint", False, str(e))

    try:
        r = post("/api/db/query", json={"db": "master", "sql": "SELECT COUNT(*) AS n FROM customers"})
        j = r.json()
        check("DB query runs read-only SELECT", "rows" in j and not j.get("error"),
              f"result={j.get('rows')}")
    except Exception as e:
        check("DB query (SELECT) endpoint", False, str(e))

    try:
        r = post("/api/db/query", json={"db": "master", "sql": "UPDATE customers SET name='x'"})
        j = r.json()
        check("DB query REJECTS write statement (safety)", bool(j.get("error")), str(j.get("error"))[:60])
    except Exception as e:
        check("DB query write-reject test", False, str(e))

    # ---- 5. Full Fetch + Sync -----------------------------------------
    section("5. FULL FETCH + SYNC" + ("" if write else "  (SKIPPED --no-write)"))
    if write:
        for label, fpath, spath in [
            ("Customer", "/api/trigger/fetch_customers", "/api/trigger/sync_customers"),
            ("Product", "/api/trigger/fetch_products", "/api/trigger/sync_products"),
            ("DC", "/api/trigger/fetch_invoices", "/api/trigger/sync_invoices"),
        ]:
            try:
                r = post(fpath).json()
                check(f"Full {label} Fetch", r.get("success") is True, json.dumps(r.get("stats", {})))
            except Exception as e:
                check(f"Full {label} Fetch", False, str(e))
            try:
                r = post(spath).json()
                check(f"Full {label} Sync", r.get("success") is True, json.dumps(r.get("stats", {})))
            except Exception as e:
                check(f"Full {label} Sync", False, str(e))

    # ---- 6. Per-row Refetch + Resync ----------------------------------
    section("6. PER-ROW REFETCH + RESYNC" + ("" if write else "  (SKIPPED --no-write)"))
    if write:
        for label, kind, rid in [("Customer", "customers", cust_id),
                                 ("Product", "products", prod_id),
                                 ("DC", "invoices", inv_id)]:
            if not rid:
                continue
            try:
                r = post(f"/api/{kind}/{rid}/refetch").json()
                # A refetch succeeds, OR gracefully reports the record was deleted
                # upstream in Tally ("not found in Tally") — both are correct handling.
                graceful = "not found in tally" in str(r.get("error", "")).lower()
                check(f"{label} row Refetch (id={rid})", r.get("success") is True or graceful,
                      str(r.get("message") or r.get("error"))[:70] + (" [graceful not-found]" if graceful else ""))
            except Exception as e:
                check(f"{label} row Refetch (id={rid})", False, str(e))
            try:
                r = post(f"/api/{kind}/{rid}/resync").json()
                check(f"{label} row Resync (id={rid})", r.get("success") is True, str(r.get("message") or r.get("error"))[:70])
            except Exception as e:
                check(f"{label} row Resync (id={rid})", False, str(e))

    return summarize()


def summarize():
    section("SUMMARY")
    total = len(RESULTS)
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    failed = [name for name, ok, _ in RESULTS if not ok]
    print(f"  {passed}/{total} passed")
    if failed:
        print("  FAILED:")
        for name in failed:
            print(f"    - {name}")
    print("=" * 62)
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
