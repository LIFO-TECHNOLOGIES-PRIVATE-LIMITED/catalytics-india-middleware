"""
One-off dev utility: create KRR customer ledgers (Sundry Debtors) in the local
Tally company via the Tally gateway (Import Data / All Masters).

Parties were taken from the KRR sales-invoice screenshots. Only SRI VENKATESWARAA
ENGINEERING had full master details (GSTIN / address) visible; the rest are created
with name + state + country (edit this file and re-run to enrich them later).

Safe to re-run: ledgers that already exist in Tally are skipped.

Usage:  py create_ledgers.py            (create)
        py create_ledgers.py --dry-run  (print the XML, do not send)
"""
import os
import re
import sys
from xml.sax.saxutils import escape

ROOT_DIR = os.path.abspath(os.path.dirname(__file__))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from config import config
import tally_client
import tally_api

COMPANY = (config.get_active_companies() or ["KRR AIR GAS"])[0]

# gstin/regtype/pincode/address are optional.
LEDGERS = [
    {"name": "SRI VENKATESWARAA ENGINEERING", "state": "Tamil Nadu", "regtype": "Regular",
     "gstin": "33AEKPD0460R1ZE", "pincode": "600124",
     "address": ["60-61, DEVELOPED PLOT, SIDCO INDUSTRIAL ESTATE", "8TH MAIN ROAD, THIRUMAZHISAI,, CHENNAI 600124"]},
    {"name": "SRI DURGA AGENCIES", "state": "Tamil Nadu"},
    {"name": "TIRUMALAI STEELS", "state": "Tamil Nadu"},
    {"name": "ANNAMALAIYAN GAS AGENCIES", "state": "Tamil Nadu"},
    {"name": "RISHI LASER LIMITED", "state": "Tamil Nadu"},
    {"name": "HEAMEL ENGINEERING INDUSTRIES PRIVATE LIMITED", "state": "Tamil Nadu"},
    {"name": "VIJAYA INSTITUTE OF TRAUMA AND ORTHOPAEDICS", "state": "Tamil Nadu"},
    {"name": "SRM INSTITUTE FOR MEDICAL SCIENCE", "state": "Tamil Nadu"},
    {"name": "KALIMA GAS AGENCIES - PONDY", "state": "Puducherry"},
]


def _ledger_xml(ld):
    x = [
        '<TALLYMESSAGE xmlns:UDF="TallyUDF">',
        f'<LEDGER NAME="{escape(ld["name"])}" ACTION="Create">',
        f'<NAME>{escape(ld["name"])}</NAME>',
        '<PARENT>Sundry Debtors</PARENT>',
        '<ISBILLWISEON>Yes</ISBILLWISEON>',
        '<AFFECTSSTOCK>No</AFFECTSSTOCK>',
        '<COUNTRYNAME>India</COUNTRYNAME>',
        f'<LEDSTATENAME>{escape(ld["state"])}</LEDSTATENAME>',
    ]
    if ld.get("gstin"):
        x.append(f'<GSTREGISTRATIONTYPE>{escape(ld.get("regtype", "Regular"))}</GSTREGISTRATIONTYPE>')
        x.append(f'<PARTYGSTIN>{escape(ld["gstin"])}</PARTYGSTIN>')
    if ld.get("pincode"):
        x.append(f'<PINCODE>{escape(ld["pincode"])}</PINCODE>')
    if ld.get("address"):
        addr = "".join(f'<ADDRESS>{escape(line)}</ADDRESS>' for line in ld["address"])
        x.append(f'<ADDRESS.LIST TYPE="String">{addr}</ADDRESS.LIST>')
        # mailing details block (helps the middleware's address fetch)
        mail_addr = "".join(f'<ADDRESS>{escape(line)}</ADDRESS>' for line in ld["address"])
        x.append(
            '<LEDMAILINGDETAILS.LIST>'
            '<APPLICABLEFROM>20170401</APPLICABLEFROM>'
            f'<MAILINGNAME>{escape(ld["name"])}</MAILINGNAME>'
            f'<ADDRESS.LIST TYPE="String">{mail_addr}</ADDRESS.LIST>'
            f'<STATE>{escape(ld["state"])}</STATE>'
            '<COUNTRY>India</COUNTRY>'
            f'<PINCODE>{escape(ld.get("pincode", ""))}</PINCODE>'
            '</LEDMAILINGDETAILS.LIST>'
        )
    x.append('</LEDGER></TALLYMESSAGE>')
    return "".join(x)


def _envelope(messages):
    return (
        '<ENVELOPE>'
        '<HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>'
        '<BODY><IMPORTDATA>'
        '<REQUESTDESC><REPORTNAME>All Masters</REPORTNAME>'
        f'<STATICVARIABLES><SVCURRENTCOMPANY>{escape(COMPANY)}</SVCURRENTCOMPANY></STATICVARIABLES>'
        '</REQUESTDESC><REQUESTDATA>'
        + "".join(messages)
        + '</REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>'
    )


def _norm(s):
    return " ".join((s or "").split()).strip().lower()


def main():
    dry = "--dry-run" in sys.argv
    print(f"Target company: {COMPANY}")
    print(f"Tally URL     : {config.TALLY_URL}")

    existing = set()
    try:
        for lg in tally_api.get_ledgers(COMPANY, config.TALLY_URL):
            nm = lg.get("NAME") or lg.get("name")
            if nm:
                existing.add(_norm(nm))
        print(f"Existing ledgers in Tally: {len(existing)}")
    except Exception as e:
        print(f"(could not list existing ledgers, will attempt all): {e}")

    todo = [ld for ld in LEDGERS if _norm(ld["name"]) not in existing]
    print(f"To create: {len(todo)}  |  already present (skipped): {len(LEDGERS) - len(todo)}")
    if not todo:
        print("Nothing to create.")
        return

    xml = _envelope([_ledger_xml(ld) for ld in todo])

    if dry:
        print("----- DRY RUN: import XML below -----")
        print(xml)
        return

    resp = tally_client.send_request(xml, config.TALLY_URL, timeout=120)

    def _tag(name):
        m = re.search(rf"<{name}>(.*?)</{name}>", resp, re.IGNORECASE | re.DOTALL)
        return m.group(1).strip() if m else "?"

    print("----- Tally import result -----")
    for t in ("CREATED", "ALTERED", "IGNORED", "ERRORS", "EXCEPTIONS"):
        print(f"  {t:11}: {_tag(t)}")
    errs = re.findall(r"<LINEERROR>(.*?)</LINEERROR>", resp, re.IGNORECASE | re.DOTALL)
    if errs:
        print("----- LINE ERRORS -----")
        for e in errs[:50]:
            print("  !", e.strip())
    else:
        print("No line errors reported.")


if __name__ == "__main__":
    main()
