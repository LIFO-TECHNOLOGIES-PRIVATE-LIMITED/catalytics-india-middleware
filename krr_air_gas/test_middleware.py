"""KRR middleware functional test suite.

Covers each middleware functionality as discrete test cases:
  1. Nos-quantity extraction (tally_client.extract_nos_quantity)
  2. Product name parsing (fetch_products.parse_stock_item_name — KRR keyword parser)
  3. Customer/ledger mapping (fetch_customers._map_ledger_to_customer)
  4. DB layer: stable hashing, JSON round-trip, schema migration (is_deleted)
  5. Sync round-trip (SQLite -> backend) — integration, skipped if backend is down
  6. Dashboard DB-browser endpoints — integration, skipped if dashboard is down

Unit tests (1-4) always run. Integration tests (5-6) skip gracefully when the
backend (:8000) or dashboard (:8787) isn't reachable.

Run:  C:/Github/env/Scripts/python.exe test_middleware.py
"""
import os
import sys
import json
import socket
import sqlite3
import tempfile
import subprocess
import unittest
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import tally_client
import fetch_products
import fetch_customers
import db
import config as cfg

PY = sys.executable
DB_PATH = os.path.join(ROOT, cfg.get_env("TALLY_DB_PATH", "data/krr_air_gas.sqlite"))
BACKEND = cfg.get_env("CATALYTICS_API_BASE_URL", "http://localhost:8000/").rstrip("/")
DASHBOARD = "http://localhost:8787"


def _reachable(url, timeout=3):
    try:
        urllib.request.urlopen(url, timeout=timeout)
        return True
    except Exception:
        return False


BACKEND_UP = _reachable(BACKEND + "/livez")
DASHBOARD_UP = _reachable(DASHBOARD + "/db")


# ─────────────────────────────── 1. Nos extraction ───────────────────────────
class TestNosExtraction(unittest.TestCase):
    f = staticmethod(tally_client.extract_nos_quantity)

    def test_main_nos(self):
        self.assertEqual(self.f("86.000 Nos = 129.000 CUB"), 86.0)

    def test_secondary_nos(self):
        self.assertEqual(self.f("28.000 CUM = 4.000 Nos"), 4.0)

    def test_description_cyl_fallback(self):
        self.assertEqual(self.f("85.500 CUM", "05CYL X 17.1 CBM = 85.5 CBM"), 5.0)

    def test_plain_nos(self):
        self.assertEqual(self.f("14 Nos"), 14.0)

    def test_no_nos_returns_none(self):
        self.assertIsNone(self.f("20.000 CUM"))

    def test_krr_cyl_not_false_matched(self):
        # "KRR CYL 535191" has no leading number before CYL -> must NOT match
        self.assertIsNone(self.f("20.000 CUM", "KRR CYL 535191, 125114"))

    def test_none_input(self):
        self.assertIsNone(self.f(None, None))


# ─────────────────────────────── 2. Product parsing ──────────────────────────
class TestProductParsing(unittest.TestCase):
    f = staticmethod(fetch_products.parse_stock_item_name)

    def test_cylinder_with_m3(self):
        r = self.f("NITROUS OXIDE 'D' TYPE CYLINDER - 17.1 M3")
        self.assertIsNotNone(r)
        self.assertEqual(r["product_type_code"], "CYL")
        self.assertEqual(r["variant_name"], "17.1 CUM")

    def test_b_type_default_variant(self):
        r = self.f("OXYGEN I.P (MEDICAL OXYGEN) 'B' TYPE CYLINDER")
        self.assertEqual(r["variant_name"], "1.5 CUM")

    def test_a_type_default_variant(self):
        r = self.f("OXYGEN 'A' TYPE CYLINDER")
        self.assertEqual(r["variant_name"], "0.75 CUM")

    def test_liquid_tank(self):
        r = self.f("LIQUID OXYGEN")
        self.assertEqual(r["product_type_code"], "TNK")
        self.assertEqual(r["unit_name"], "LTR")

    def test_pallet(self):
        r = self.f("SOME PALLET 105")
        self.assertEqual(r["product_type_code"], "PLT")

    def test_unrecognized_returns_none(self):
        self.assertIsNone(self.f("Random Thing 123"))


# ─────────────────────────────── 3. Customer mapping ─────────────────────────
class TestCustomerMapping(unittest.TestCase):
    def test_normalize_collapses_whitespace(self):
        self.assertEqual(fetch_customers._normalize_customer_name("  A   B  "), "A B")

    def test_map_ledger_fields(self):
        c = fetch_customers._map_ledger_to_customer(
            {"NAME": "SRI DURGA  AGENCIES", "GUID": "g1", "GSTIN": ":33ABC1234",
             "STATE": "Tamil Nadu", "MOBILE": "99999"},
            "KRR AIR GAS",
        )
        self.assertEqual(c["name"], "SRI DURGA AGENCIES")       # whitespace collapsed
        self.assertEqual(c["tally_guid"], "g1")
        self.assertEqual(c["gstin"], "33ABC1234")               # leading ':' stripped
        self.assertEqual(c["state"], "Tamil Nadu")
        self.assertEqual(c["phone"], "99999")
        self.assertEqual(c["tally_company"], "KRR AIR GAS")

    def test_map_ledger_address_fallback(self):
        c = fetch_customers._map_ledger_to_customer(
            {"NAME": "X", "ADDRESSES": ["L1", "L2"]}, "KRR AIR GAS")
        self.assertEqual(c["address"], "L1, L2")


# ─────────────────────────────── 4. DB layer ────────────────────────────────
class TestDbLayer(unittest.TestCase):
    def test_stable_hash_ignores_volatile_fields(self):
        a = {"NAME": "X", "ALTERID": "1", "ALTEREDON": "t1"}
        b = {"NAME": "X", "ALTERID": "99", "ALTEREDON": "t2"}
        self.assertEqual(db.stable_hash(a), db.stable_hash(b))

    def test_stable_hash_detects_real_change(self):
        self.assertNotEqual(db.stable_hash({"NAME": "X"}), db.stable_hash({"NAME": "Y"}))

    def test_json_round_trip(self):
        self.assertEqual(db.json_loads(db.json_dumps({"a": 1, "b": [2, 3]})), {"a": 1, "b": [2, 3]})

    def test_sha256_deterministic(self):
        self.assertEqual(db.sha256_text("abc"), db.sha256_text("abc"))

    def test_migrate_adds_is_deleted(self):
        fd, path = tempfile.mkstemp(suffix=".sqlite")
        os.close(fd)
        try:
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE delivery_notes (id INTEGER PRIMARY KEY)")
            conn.commit()
            db.migrate_db(conn)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(delivery_notes)").fetchall()}
            self.assertIn("is_deleted", cols)
            conn.close()
        finally:
            os.remove(path)


# ─────────────────────────────── 5. Sync round-trip ─────────────────────────
@unittest.skipUnless(BACKEND_UP, "backend (:8000) not reachable")
class TestSyncRoundTrip(unittest.TestCase):
    def test_dc_resync(self):
        """Reset one already-synced DC, run sync_catalytics, assert it re-syncs OK."""
        con = sqlite3.connect(DB_PATH)
        row = con.execute(
            "SELECT delivery_note_id FROM sync_status WHERE is_synced=1 ORDER BY delivery_note_id LIMIT 1"
        ).fetchone()
        self.assertIsNotNone(row, "no synced DC to test with")
        dn_id = row[0]
        con.execute("UPDATE sync_status SET is_synced=0, attempts=0, payload_hash=NULL WHERE delivery_note_id=?", (dn_id,))
        con.commit()
        con.close()

        res = subprocess.run([PY, "sync_catalytics.py"],
                             cwd=ROOT, capture_output=True, text=True, timeout=120)
        combined = res.stdout + res.stderr
        self.assertEqual(res.returncode, 0, msg=combined[-500:])
        self.assertIn("failed=0", combined, msg=combined[-500:])

        con = sqlite3.connect(DB_PATH)
        synced = con.execute("SELECT is_synced FROM sync_status WHERE delivery_note_id=?", (dn_id,)).fetchone()[0]
        con.close()
        self.assertEqual(synced, 1, "DC not back to is_synced=1 after re-sync")

    def test_no_pending_is_clean(self):
        """Running sync when nothing is pending must succeed cleanly."""
        res = subprocess.run([PY, "sync_products.py"], cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(res.returncode, 0, msg=(res.stdout + res.stderr)[-400:])


# ─────────────────────────────── 6. Dashboard DB browser ────────────────────
@unittest.skipUnless(DASHBOARD_UP, "dashboard (:8787) not reachable")
class TestDashboardEndpoints(unittest.TestCase):
    def _get(self, path):
        return json.loads(urllib.request.urlopen(DASHBOARD + path, timeout=6).read())

    def test_db_meta_lists_tables(self):
        meta = self._get("/api/db/meta")
        dbs = meta.get("databases", [])
        self.assertTrue(dbs, "no databases listed")
        names = {t["name"] for t in dbs[0].get("tables", [])}
        self.assertIn("delivery_notes", names)
        self.assertIn("customers", names)

    def test_db_rows_returns_full_values(self):
        d = self._get("/api/db/rows?db=master&table=delivery_notes&limit=1&offset=0")
        self.assertIn("columns", d)
        self.assertIn("rows", d)
        self.assertGreaterEqual(d.get("total", 0), 1)
        # data_json must come back complete (parseable), not server-truncated
        if "data_json" in d["columns"] and d["rows"]:
            v = d["rows"][0][d["columns"].index("data_json")]
            json.loads(v)  # raises if truncated/invalid

    def test_db_browser_page_has_cell_view(self):
        html = urllib.request.urlopen(DASHBOARD + "/db", timeout=6).read().decode("utf-8", "ignore")
        self.assertIn("function showCell(", html)  # click-to-view full cell value


if __name__ == "__main__":
    print(f"backend(:8000) up={BACKEND_UP}  dashboard(:8787) up={DASHBOARD_UP}\n")
    unittest.main(verbosity=2)
