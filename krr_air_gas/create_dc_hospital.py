"""
Create ONE Delivery Note (DC) in the local KRR Tally that exactly replicates the
GST invoice KRRVLM262701688 / TN01262701672 for GOVERNMENT CUDDALORE MEDICAL
COLLEGE HOSPITAL -- same 3 items, quantities, rates, amounts AND the per-line
"Description of Goods" text.

Key Tally requirements handled here:
  * compound-unit quantity entered in each item's BASE unit (Tally derives the
    alternate unit from the item master conversion).
  * explicit AMOUNT so rate/qty rounding can never drift from the invoice.
  * per-line description via <BASICUSERDESCRIPTION.LIST>.
  * godown (batch) allocation -- KRR company has multiple godowns enabled, so a
    line without it is silently rejected (EXCEPTIONS>0, CREATED=0).

Usage:  py create_dc_hospital.py            (create, dated today)
        py create_dc_hospital.py --date 20261013
        py create_dc_hospital.py --dry-run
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
VCHTYPE = "DELEVERY NOTE - VALLAM"        # the KRRVLM... delivery-note series
GODOWN = "Main Location"
PARTY = "THE HOSPITAL SUPERINTENDENT GOVERNMENT CUDDALORE MEDICAL COLLEGE HOSPITAL"
REFERENCE = "KRRVLM262701688"
ORDERREF = "744/N5/2025, 744/S2/2026"

DATE = date.today().strftime("%Y%m%d")
if "--date" in sys.argv:
    DATE = sys.argv[sys.argv.index("--date") + 1]

# qty  -> ACTUALQTY string in the item's BASE unit (Tally computes the alt unit)
# rate -> exactly as printed in the invoice "Rate / per" columns
# amount -> locked to the invoice Amount column
ITEMS = [
    {
        "name": "(179) OXYGEN I.P (MEDICAL OXYGEN) 'D' TYPE CYLINDER - 7.1 M3",
        "qty": "28.4 CUM", "rate": "20.00/CUM", "amount": 568.00,
        "desc": ["04 CYL X 7.1 =28.4 CBM",
                 "Customer Own Medical Oxygen Cylinders"],
    },
    {
        "name": "(181) OXYGEN I.P (MEDICAL OXYGEN) 'B' TYPE CYLINDER - 1.5 M3",
        "qty": "86 Nos", "rate": "25.00/CUB", "amount": 3225.00,
        "desc": ["86CYL X 1.5 = 129 CUB",
                 "Customer Own Medical Oxygen Cylinders"],
    },
    {
        "name": "(222) NITROUS OXIDE 'D' TYPE CYLINDER - 17.1 M3",
        "qty": "85.5 CUM", "rate": "280.00/CUM", "amount": 23940.00,
        "desc": ["05CYL X 17.1 CBM = 85.5 CBM",
                 "KRR CYL 535191, 125114, 1147, 1035, 1024."],
    },
]


def _desc_block(lines):
    out = ""
    for ln in lines:
        out += ("<BASICUSERDESCRIPTION.LIST>"
                f"<BASICUSERDESCRIPTION>{escape(ln)}</BASICUSERDESCRIPTION>"
                "</BASICUSERDESCRIPTION.LIST>")
    return out


def _inv_line(it):
    qty = it["qty"]
    amt = f"{it['amount']:.2f}"
    return (
        "<ALLINVENTORYENTRIES.LIST>"
        f"<STOCKITEMNAME>{escape(it['name'])}</STOCKITEMNAME>"
        f"{_desc_block(it['desc'])}"
        "<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>"
        f"<RATE>{it['rate']}</RATE>"
        f"<AMOUNT>{amt}</AMOUNT>"
        f"<ACTUALQTY>{qty}</ACTUALQTY>"
        f"<BILLEDQTY>{qty}</BILLEDQTY>"
        "<BATCHALLOCATIONS.LIST>"
        f"<GODOWNNAME>{escape(GODOWN)}</GODOWNNAME>"
        "<BATCHNAME>Primary Batch</BATCHNAME>"
        f"<AMOUNT>{amt}</AMOUNT>"
        f"<ACTUALQTY>{qty}</ACTUALQTY>"
        f"<BILLEDQTY>{qty}</BILLEDQTY>"
        "</BATCHALLOCATIONS.LIST>"
        "</ALLINVENTORYENTRIES.LIST>"
    )


def dc_xml(action="Create", guid=None):
    inv = "".join(_inv_line(it) for it in ITEMS)
    guid_tag = f"<GUID>{escape(guid)}</GUID>" if guid else ""
    return (
        '<TALLYMESSAGE xmlns:UDF="TallyUDF">'
        f'<VOUCHER VCHTYPE="{escape(VCHTYPE)}" ACTION="{action}">'
        f"{guid_tag}"
        f"<DATE>{DATE}</DATE><EFFECTIVEDATE>{DATE}</EFFECTIVEDATE>"
        f"<VOUCHERTYPENAME>{escape(VCHTYPE)}</VOUCHERTYPENAME>"
        f"<REFERENCE>{escape(REFERENCE)}</REFERENCE>"
        f"<BASICORDERREF>{escape(ORDERREF)}</BASICORDERREF>"
        f"<PARTYLEDGERNAME>{escape(PARTY)}</PARTYLEDGERNAME>"
        f"<BASICBUYERNAME>{escape(PARTY)}</BASICBUYERNAME>"
        f"<PARTYNAME>{escape(PARTY)}</PARTYNAME>"
        f"{inv}</VOUCHER></TALLYMESSAGE>"
    )


def _envelope(messages):
    return (
        "<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
        "<BODY><IMPORTDATA><REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME>"
        f"<STATICVARIABLES><SVCURRENTCOMPANY>{escape(COMPANY)}</SVCURRENTCOMPANY></STATICVARIABLES>"
        "</REQUESTDESC><REQUESTDATA>" + "".join(messages) + "</REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
    )


def main():
    print(f"Company: {COMPANY} | Type: {VCHTYPE} | Date: {DATE}")
    action, guid = "Create", None
    if "--alter" in sys.argv:
        action, guid = "Alter", sys.argv[sys.argv.index("--alter") + 1]
    if "--dry-run" in sys.argv:
        print(_envelope([dc_xml(action, guid)]))
        return
    resp = tally_client.send_request(_envelope([dc_xml(action, guid)]), config.TALLY_URL, timeout=120)

    def tag(n):
        m = re.search(rf"<{n}>(.*?)</{n}>", resp, re.IGNORECASE | re.DOTALL)
        return m.group(1).strip() if m else "?"

    print(f"created={tag('CREATED')} altered={tag('ALTERED')} "
          f"exceptions={tag('EXCEPTIONS')} errors={tag('ERRORS')} lastvchid={tag('LASTVCHID')}")
    for e in re.findall(r"<LINEERROR>(.*?)</LINEERROR>", resp, re.IGNORECASE | re.DOTALL)[:50]:
        print("  !", e.strip())


if __name__ == "__main__":
    main()
