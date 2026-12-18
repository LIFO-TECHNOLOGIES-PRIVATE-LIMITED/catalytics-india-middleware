"""
One-off dev utility: create sample Delivery Notes (DCs) and related Sales invoices
in the local Tally KRR company, so the middleware's DC fetch and sales-invoice fetch
have transaction data to pull.

Uses existing parties (Sundry Debtors) and existing stock items. Invoices post GST
18% via the SALES - TMZ / CGST OUTPUT TAX / SGST OUTPUT TAX ledgers.

Usage:  py create_vouchers.py            (create)
        py create_vouchers.py --dry-run
"""
import os
import re
import sys
from datetime import date
from xml.sax.saxutils import escape

ROOT_DIR = os.path.abspath(os.path.dirname(__file__))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from config import config
import tally_client

COMPANY = (config.get_active_companies() or ["KRR AIR GAS"])[0]
# Current system date (YYYYMMDD) so vouchers land on today and stay inside the
# default DC / sales-invoice fetch window. Override with --date YYYYMMDD.
DATE = date.today().strftime("%Y%m%d")
if "--date" in sys.argv:
    DATE = sys.argv[sys.argv.index("--date") + 1]
SALES_LEDGER = "SALES - TMZ"
# KRR's company has "Maintain multiple godowns" enabled, so every inventory line
# MUST carry a godown (batch) allocation or Tally silently rejects the whole
# voucher (EXCEPTIONS>0, CREATED=0). "Main Location" is the default godown.
GODOWN = "Main Location"

OX = "(010) OXYGEN GAS 'D' TYPE CYLINDER- 7.0 M3"
AR = "(049) ARGON GAS (4.5GRADE) 'D' TYPE CYLINDER - 7.0 M3"
N2 = "(033) NITROGEN GAS (4.5 GRADE) 'D' TYPE CYLINDER - 6.0 M3"
CO2 = "(084) CARBON DIOXIDE 'D' TYPE CYLINDER - 31 KGS"
MOX = "(016) OXYGEN I.P (MEDICAL OXYGEN) 'D' TYPE CYLINDER - 10 M3"

# Delivery Notes (no GST) - party + inventory.
# Quantities are entered in Nos (cylinder count) since the KRR rule requires a Nos
# quantity per line; items carry a Nos alternate unit so Tally records "<CUM> = <Nos>".
# Each DC also needs a reference (ref) so the run loop processes it (matches DC_REFERENCE_KEYWORDS).
DCS = [
    {"no": "KRR-DC-001", "party": "SRI VENKATESWARAA ENGINEERING", "ref": "delivery",
     "items": [{"name": OX, "qty": 20, "unit": "Nos", "rate": 350},
               {"name": AR, "qty": 10, "unit": "Nos", "rate": 1435}]},
    {"no": "KRR-DC-002", "party": "ANNAMALAIYAN GAS AGENCIES", "ref": "delivery",
     "items": [{"name": N2, "qty": 12, "unit": "Nos", "rate": 240},
               {"name": CO2, "qty": 5, "unit": "Nos", "rate": 310}]},
    {"no": "KRR-DC-003", "party": "TIRUMALAI STEELS", "ref": "delivery",
     "items": [{"name": MOX, "qty": 8, "unit": "Nos", "rate": 500}]},
]

# Sales invoices (GST 18%) - related to the same parties/items
INVOICES = [
    {"no": "KRR-INV-001", "party": "SRI VENKATESWARAA ENGINEERING", "gst": 18,
     "items": [{"name": OX, "qty": 20, "unit": "Nos", "rate": 350},
               {"name": AR, "qty": 10, "unit": "Nos", "rate": 1435}]},
    {"no": "KRR-INV-002", "party": "ANNAMALAIYAN GAS AGENCIES", "gst": 18,
     "items": [{"name": N2, "qty": 12, "unit": "Nos", "rate": 240},
               {"name": CO2, "qty": 5, "unit": "Nos", "rate": 310}]},
    {"no": "KRR-INV-003", "party": "TIRUMALAI STEELS", "gst": 18,
     "items": [{"name": MOX, "qty": 8, "unit": "Nos", "rate": 500}]},
]

TEST_VOUCHERS = [("Delivery Note", "TST-DC-1"), ("Sales", "TST-INV-2"), ("Sales", "TST-INV-GST")]


def _g(n):
    return "%g" % n


def _inv_lines(items, deemed_positive):
    out = ""
    for it in items:
        amt = round(it["qty"] * it["rate"], 2)
        qty = f"{_g(it['qty'])} {it['unit']}"
        out += (
            "<INVENTORYALLOCATIONS.LIST>"
            f"<STOCKITEMNAME>{escape(it['name'])}</STOCKITEMNAME>"
            f"<ISDEEMEDPOSITIVE>{deemed_positive}</ISDEEMEDPOSITIVE>"
            f"<RATE>{it['rate']:.2f}/{it['unit']}</RATE>"
            f"<AMOUNT>{amt:.2f}</AMOUNT>"
            f"<ACTUALQTY>{qty}</ACTUALQTY>"
            f"<BILLEDQTY>{qty}</BILLEDQTY>"
            "<BATCHALLOCATIONS.LIST>"
            f"<GODOWNNAME>{escape(GODOWN)}</GODOWNNAME>"
            f"<AMOUNT>{amt:.2f}</AMOUNT>"
            f"<ACTUALQTY>{qty}</ACTUALQTY>"
            f"<BILLEDQTY>{qty}</BILLEDQTY>"
            "</BATCHALLOCATIONS.LIST>"
            "</INVENTORYALLOCATIONS.LIST>"
        )
    return out


def dc_xml(dc):
    inv = ""
    for it in dc["items"]:
        amt = round(it["qty"] * it["rate"], 2)
        qty = f"{_g(it['qty'])} {it['unit']}"
        inv += (
            "<ALLINVENTORYENTRIES.LIST>"
            f"<STOCKITEMNAME>{escape(it['name'])}</STOCKITEMNAME>"
            "<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>"
            f"<RATE>{it['rate']:.2f}/{it['unit']}</RATE>"
            f"<AMOUNT>{amt:.2f}</AMOUNT>"
            f"<ACTUALQTY>{qty}</ACTUALQTY>"
            f"<BILLEDQTY>{qty}</BILLEDQTY>"
            "<BATCHALLOCATIONS.LIST>"
            f"<GODOWNNAME>{escape(GODOWN)}</GODOWNNAME>"
            f"<AMOUNT>{amt:.2f}</AMOUNT>"
            f"<ACTUALQTY>{qty}</ACTUALQTY>"
            f"<BILLEDQTY>{qty}</BILLEDQTY>"
            "</BATCHALLOCATIONS.LIST>"
            "</ALLINVENTORYENTRIES.LIST>"
        )
    ref = escape(dc.get("ref", "delivery"))
    return (
        '<TALLYMESSAGE xmlns:UDF="TallyUDF"><VOUCHER VCHTYPE="Delivery Note" ACTION="Create">'
        f"<DATE>{DATE}</DATE><VOUCHERTYPENAME>Delivery Note</VOUCHERTYPENAME>"
        f"<VOUCHERNUMBER>{escape(dc['no'])}</VOUCHERNUMBER>"
        f"<REFERENCE>{ref}</REFERENCE><BASICORDERREF>{ref}</BASICORDERREF>"
        f"<PARTYLEDGERNAME>{escape(dc['party'])}</PARTYLEDGERNAME>"
        f"<BASICBUYERNAME>{escape(dc['party'])}</BASICBUYERNAME>"
        f"{inv}</VOUCHER></TALLYMESSAGE>"
    )


def inv_xml(iv):
    taxable = round(sum(it["qty"] * it["rate"] for it in iv["items"]), 2)
    cgst = round(taxable * iv["gst"] / 200.0, 2)
    sgst = cgst
    tax = cgst + sgst
    total = round(taxable + tax, 2)
    return (
        '<TALLYMESSAGE xmlns:UDF="TallyUDF"><VOUCHER VCHTYPE="Sales" ACTION="Create">'
        f"<DATE>{DATE}</DATE><VOUCHERTYPENAME>Sales</VOUCHERTYPENAME>"
        f"<VOUCHERNUMBER>{escape(iv['no'])}</VOUCHERNUMBER>"
        f"<PARTYLEDGERNAME>{escape(iv['party'])}</PARTYLEDGERNAME>"
        f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{escape(iv['party'])}</LEDGERNAME>"
        f"<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>-{total:.2f}</AMOUNT></ALLLEDGERENTRIES.LIST>"
        f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{escape(SALES_LEDGER)}</LEDGERNAME>"
        f"<ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>{taxable:.2f}</AMOUNT>"
        f"{_inv_lines(iv['items'], 'No')}</ALLLEDGERENTRIES.LIST>"
        f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>CGST OUTPUT TAX</LEDGERNAME>"
        f"<ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>{cgst:.2f}</AMOUNT></ALLLEDGERENTRIES.LIST>"
        f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>SGST OUTPUT TAX</LEDGERNAME>"
        f"<ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>{sgst:.2f}</AMOUNT></ALLLEDGERENTRIES.LIST>"
        "</VOUCHER></TALLYMESSAGE>"
    )


def delete_xml(vtype, number):
    return (
        '<TALLYMESSAGE xmlns:UDF="TallyUDF">'
        f'<VOUCHER ACTION="Delete" VCHTYPE="{escape(vtype)}">'
        f"<DATE>{DATE}</DATE><VOUCHERTYPENAME>{escape(vtype)}</VOUCHERTYPENAME>"
        f"<VOUCHERNUMBER>{escape(number)}</VOUCHERNUMBER>"
        "</VOUCHER></TALLYMESSAGE>"
    )


def _envelope(messages):
    return (
        "<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
        "<BODY><IMPORTDATA><REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME>"
        f"<STATICVARIABLES><SVCURRENTCOMPANY>{escape(COMPANY)}</SVCURRENTCOMPANY></STATICVARIABLES>"
        "</REQUESTDESC><REQUESTDATA>" + "".join(messages) + "</REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
    )


def _send(label, messages):
    resp = tally_client.send_request(_envelope(messages), config.TALLY_URL, timeout=120)

    def tag(n):
        m = re.search(rf"<{n}>(.*?)</{n}>", resp, re.IGNORECASE | re.DOTALL)
        return m.group(1).strip() if m else "?"

    print(f"[{label}] created={tag('CREATED')} altered={tag('ALTERED')} "
          f"deleted={tag('DELETED')} exceptions={tag('EXCEPTIONS')} errors={tag('ERRORS')}")
    for e in re.findall(r"<LINEERROR>(.*?)</LINEERROR>", resp, re.IGNORECASE | re.DOTALL)[:50]:
        print("    !", e.strip())


def main():
    print(f"Company: {COMPANY} | URL: {config.TALLY_URL} | Date: {DATE}")
    if "--dry-run" in sys.argv:
        print(_envelope([dc_xml(d) for d in DCS] + [inv_xml(i) for i in INVOICES]))
        return
    dcs_only = "--dcs-only" in sys.argv
    # delivery notes
    _send("delivery-notes", [dc_xml(d) for d in DCS])
    if dcs_only:
        return
    # sales invoices
    _send("sales-invoices", [inv_xml(i) for i in INVOICES])


if __name__ == "__main__":
    main()
