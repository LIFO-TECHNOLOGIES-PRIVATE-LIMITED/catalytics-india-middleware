"""LIVE test for the strict Other-Reference keyword gate (needs local Tally running).

Creates a set of Delivery Notes in the local KRR company, each with a different
Other Reference value, then fetches them back from Tally's Day Book and applies the
exact-match gate (fetch_invoices._FETCHABLE_REF_EXACT) — proving the change works on
REAL Tally data.

Tally's Day Book HIDES post-dated vouchers (date > working date), so the test auto-
detects Tally's working date (latest existing voucher date) and creates/fetches there.

  py test_ref_filter_live.py            # create + fetch + report
  py test_ref_filter_live.py --cleanup  # delete the TSTREF-* test DCs again
"""
import os
import sys
from datetime import date
from xml.sax.saxutils import escape

ROOT = os.path.abspath(os.path.dirname(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from config import config
import tally_client
import tally_api
from create_vouchers import _envelope, _send, GODOWN, OX, COMPANY
from fetch_invoices import _FETCHABLE_REF_EXACT

PARTY = "SRI VENKATESWARAA ENGINEERING"
TODAY = date.today().strftime("%Y%m%d")

# (voucher number, Other Reference value, expected outcome)
TESTS = [
    ("TSTREF-DELIVERY",  "delivery",           "FETCH"),
    ("TSTREF-DELEVERY",  "delevery",           "FETCH"),   # misspelling now accepted
    ("TSTREF-D",         "D",                  "FETCH"),
    ("TSTREF-CUSTOMER",  "customer",           "FETCH"),   # new keyword
    ("TSTREF-C",         "C",                  "FETCH"),
    ("TSTREF-PICKUP",    "customer pickup",    "FETCH"),
    ("TSTREF-SUPPLIER",  "supplier",           "SKIP"),
    ("TSTREF-EMPTY",     "",                   "SKIP"),
    ("TSTREF-PHRASE",    "delivery note",      "SKIP"),    # keyword + extra words
    ("TSTREF-COMPLAINT", "customer complaint", "SKIP"),    # embedded keyword
]
TEST_NOS = {t[0] for t in TESTS}


def _detect_working_date():
    """Tally's Day Book hides post-dated vouchers; the working date = latest existing
    voucher date. Create/fetch there so the test DCs are visible."""
    vs = tally_client._fetch_day_book_vouchers(COMPANY, config.TALLY_URL, "20250101", "20261231")
    dates = sorted(d for d in {(v.get("DATE") or "").strip() for v in vs} if d.isdigit())
    return dates[-1] if dates else TODAY


def dc_xml(no, ref, dte):
    qty, rate = "20 Nos", 350.0
    amt = 20 * rate
    inv = (
        "<ALLINVENTORYENTRIES.LIST>"
        f"<STOCKITEMNAME>{escape(OX)}</STOCKITEMNAME>"
        "<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>"
        f"<RATE>{rate:.2f}/Nos</RATE><AMOUNT>{amt:.2f}</AMOUNT>"
        f"<ACTUALQTY>{qty}</ACTUALQTY><BILLEDQTY>{qty}</BILLEDQTY>"
        "<BATCHALLOCATIONS.LIST>"
        f"<GODOWNNAME>{escape(GODOWN)}</GODOWNNAME>"
        f"<AMOUNT>{amt:.2f}</AMOUNT><ACTUALQTY>{qty}</ACTUALQTY><BILLEDQTY>{qty}</BILLEDQTY>"
        "</BATCHALLOCATIONS.LIST></ALLINVENTORYENTRIES.LIST>"
    )
    r = escape(ref)
    refxml = f"<REFERENCE>{r}</REFERENCE><BASICORDERREF>{r}</BASICORDERREF>" if ref else ""
    return (
        '<TALLYMESSAGE xmlns:UDF="TallyUDF"><VOUCHER VCHTYPE="Delivery Note" ACTION="Create">'
        f"<DATE>{dte}</DATE><VOUCHERTYPENAME>Delivery Note</VOUCHERTYPENAME>"
        f"<VOUCHERNUMBER>{escape(no)}</VOUCHERNUMBER>"
        f"{refxml}"
        f"<PARTYLEDGERNAME>{escape(PARTY)}</PARTYLEDGERNAME>"
        f"<BASICBUYERNAME>{escape(PARTY)}</BASICBUYERNAME>"
        f"{inv}</VOUCHER></TALLYMESSAGE>"
    )


def del_xml(no, dte):
    return (
        '<TALLYMESSAGE xmlns:UDF="TallyUDF"><VOUCHER ACTION="Delete" VCHTYPE="Delivery Note">'
        f"<DATE>{dte}</DATE><VOUCHERTYPENAME>Delivery Note</VOUCHERTYPENAME>"
        f"<VOUCHERNUMBER>{escape(no)}</VOUCHERNUMBER></VOUCHER></TALLYMESSAGE>"
    )


def _gate(voucher):
    reference = (voucher.get("OTHERREFERENCE") or voucher.get("BASICORDERREF") or "").strip()
    norm = " ".join(reference.split()).lower()
    return reference, (norm in _FETCHABLE_REF_EXACT)


def main():
    wdate = _detect_working_date()
    print(f"Company: {COMPANY} | URL: {config.TALLY_URL} | Tally working date: {wdate}\n")

    if "--cleanup" in sys.argv:
        # delete at the working date AND at today (in case post-dated ones were created earlier)
        msgs = [del_xml(no, wdate) for no, _, _ in TESTS] + [del_xml(no, TODAY) for no, _, _ in TESTS]
        _send("cleanup", msgs)
        return

    # 1. Create the test DCs in Tally on the working date
    _send("create-test-dcs", [dc_xml(no, ref, wdate) for no, ref, _ in TESTS])

    # 2. Fetch them back from Tally's Day Book (same call the middleware uses)
    vouchers = tally_api.get_delivery_notes(COMPANY, config.TALLY_URL, wdate, wdate)
    by_no = {}
    for v in vouchers:
        n = (v.get("VOUCHERNUMBER") or "").strip()
        if n in TEST_NOS:
            by_no[n] = v

    # 3. Apply the strict gate and compare to expectation
    print("\n" + "=" * 80)
    print("STRICT OTHER-REFERENCE GATE - live result")
    print("=" * 80)
    print("%-20s %-22s %-7s %-9s %s" % ("DC NUMBER", "OTHER REF (in Tally)", "GATE", "EXPECTED", "OK?"))
    print("-" * 80)
    passed = failed = 0
    for no, ref, expected in TESTS:
        v = by_no.get(no)
        if v is None:
            print("%-20s %-22s %-7s %-9s %s" % (no, "(not returned)", "-", expected, "?? NOT FOUND"))
            failed += 1
            continue
        got_ref, fetched = _gate(v)
        decision = "FETCH" if fetched else "SKIP"
        ok = (decision == expected)
        passed += ok
        failed += (not ok)
        print("%-20s %-22s %-7s %-9s %s" % (no, repr(got_ref), decision, expected, "OK" if ok else "*** MISMATCH"))

    print("-" * 80)
    print(f"PASS={passed}  FAIL={failed}  (DCs returned by Tally: {len(by_no)}/{len(TESTS)})")
    print("\nRun 'py test_ref_filter_live.py --cleanup' to delete the TSTREF-* test DCs.")


if __name__ == "__main__":
    main()
