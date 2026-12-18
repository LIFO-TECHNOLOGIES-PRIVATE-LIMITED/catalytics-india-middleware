"""
One-off dev utility: create KRR stock items (+ their units and stock groups) in the
local Tally company via the Tally gateway (Import Data / All Masters).

Standard fields only (name, part no, group, base unit, alternate unit + conversion,
HSN, GST rate/taxability, type of supply, description). The custom TDL fields
(Stock Type / Product No. / Prod Group) are NOT set - they need the production add-on.

Safe to re-run: stock items that already exist in Tally are skipped.

Usage:  py create_stock_items.py            (create)
        py create_stock_items.py --dry-run  (print the XML, do not send)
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

COMPANY = config.TALLY_COMPANY if hasattr(config, "TALLY_COMPANY") else (config.get_active_companies() or ["KRR AIR GAS"])[0]

UNITS = ["Nos", "CBM", "LTR", "KGS"]

GROUPS = [
    "INDUSTRIAL OXYGEN - CBM",
    "ARGON GASES",
    "LIQUID NITROGEN-LTR",
    "LIQUID NITROGEN-CBM",
    "NITROGEN GASES",
    "MEDICAL OXYGEN GASES",
    "CARBON DIOXIDE",
    "CYLINDER HANDLING CHARGES",
    "LIQUID NITROGEN",
    "LIQUID OXYGEN",
]

# base_unit = primary unit; alt_unit/alt_per encode "1 <alt_unit> = <alt_per> <base_unit>"
# (the standard Tally alternate-unit relationship). gst = total rate %%.
ITEMS = [
    # --- Documented masters (from ITEM screenshots) ---
    {"name": "(010) OXYGEN GAS 'D' TYPE CYLINDER- 7.0 M3", "part": "M01GOX0010", "group": "INDUSTRIAL OXYGEN - CBM", "base": "CUM", "alt": "Nos", "alt_per": 7,    "hsn": "28044090", "gst": 18, "desc": ""},
    {"name": "(060) ARGON + CO2 MIX (ACM 80/20) 'D' TYPE CYLINDER - 7.5 M3", "part": "M03ACM0060", "group": "ARGON GASES", "base": "CUM", "alt": "Nos", "alt_per": 7.5,  "hsn": "", "gst": 18, "desc": ""},
    {"name": "(049) ARGON GAS (4.5GRADE) 'D' TYPE CYLINDER - 7.0 M3", "part": "M03GAR0049", "group": "ARGON GASES", "base": "CUM", "alt": "Nos", "alt_per": 7,    "hsn": "28042100", "gst": 18, "desc": ""},
    {"name": "(029) LIQUID NITROGEN IN CRYOCAN", "part": "M02LIN0029", "group": "LIQUID NITROGEN-LTR", "base": "LTR", "alt": None, "alt_per": None, "hsn": "28043000", "gst": 18, "desc": "LIQUID NITROGEN"},
    {"name": "(033) NITROGEN GAS (4.5 GRADE) 'D' TYPE CYLINDER - 6.0 M3", "part": "M02GAN0033", "group": "NITROGEN GASES", "base": "CUM", "alt": "Nos", "alt_per": 6,    "hsn": "28043000", "gst": 18, "desc": ""},
    {"name": "(027) LIQUID NITROGEN IN MBC/PCC - LTR", "part": "M02LIN0027", "group": "LIQUID NITROGEN-LTR", "base": "LTR", "alt": None, "alt_per": None, "hsn": "2804300", "gst": 18, "desc": ""},
    {"name": "(016) OXYGEN I.P (MEDICAL OXYGEN) 'D' TYPE CYLINDER - 10 M3", "part": "M01MOX0016", "group": "MEDICAL OXYGEN GASES", "base": "CUM", "alt": "Nos", "alt_per": 10,   "hsn": "28044010", "gst": 5,  "desc": ""},
    {"name": "(028) LIQUID NITROGEN IN MBC/PCC - CBM", "part": "M02LIN0028", "group": "LIQUID NITROGEN-CBM", "base": "CUM", "alt": "LTR", "alt_per": 0.71, "hsn": "28043000", "gst": 18, "desc": "LIQUID NITROGEN"},

    # --- Invoice-only items (attributes inferred; verify later) ---
    {"name": "(024) OXYGEN I.P (MEDICAL OXYGEN) 'A' TYPE CYLINDER - NOS", "part": "M01MOX0024", "group": "MEDICAL OXYGEN GASES", "base": "Nos", "alt": None, "alt_per": None, "hsn": "28044010", "gst": 5, "desc": ""},
    {"name": "(023) OXYGEN I.P (MEDICAL OXYGEN) 'B' TYPE CYLINDER - NOS", "part": "M01MOX0023", "group": "MEDICAL OXYGEN GASES", "base": "Nos", "alt": None, "alt_per": None, "hsn": "28044010", "gst": 5, "desc": ""},
    {"name": "(019) OXYGEN I.P (MEDICAL OXYGEN) 'D' TYPE CYLINDER - 7.0 M3", "part": "M01MOX0019", "group": "MEDICAL OXYGEN GASES", "base": "CUM", "alt": "Nos", "alt_per": 7,    "hsn": "28044010", "gst": 5, "desc": ""},
    {"name": "(020) OXYGEN I.P (MEDICAL OXYGEN) 'B' TYPE CYLINDER - 1.5 M3", "part": "M01MOX0020", "group": "MEDICAL OXYGEN GASES", "base": "CUM", "alt": "Nos", "alt_per": 1.5,  "hsn": "28044010", "gst": 5, "desc": ""},
    {"name": "(021) OXYGEN LP (MEDICAL OXYGEN) 'A' TYPE CYLINDER - 0.75 M3", "part": "M01MOX0021", "group": "MEDICAL OXYGEN GASES", "base": "CUM", "alt": "Nos", "alt_per": 0.75, "hsn": "28044010", "gst": 5, "desc": ""},
    {"name": "(084) CARBON DIOXIDE 'D' TYPE CYLINDER - 31 KGS", "part": "M04GCO0084", "group": "CARBON DIOXIDE", "base": "Nos", "alt": None, "alt_per": None, "hsn": "28112100", "gst": 18, "desc": ""},
    {"name": "(249) CYLINDER HANDLING CHARGES - MEDICAL OXYGEN 'A' TYPE", "part": "", "group": "CYLINDER HANDLING CHARGES", "base": "Nos", "alt": None, "alt_per": None, "hsn": "", "gst": 18, "desc": ""},
    {"name": "(248) CYLINDER HANDLING CHARGES - MEDICAL OXYGEN 'B' TYPE", "part": "", "group": "CYLINDER HANDLING CHARGES", "base": "Nos", "alt": None, "alt_per": None, "hsn": "", "gst": 18, "desc": ""},
    {"name": "(152) CYLINDER HANDLING CHARGES - MEDICAL OXYGEN 'B' TYPE", "part": "", "group": "CYLINDER HANDLING CHARGES", "base": "CUM", "alt": "Nos", "alt_per": 1.5,  "hsn": "", "gst": 18, "desc": ""},
    {"name": "(153) CYLINDER HANDLING CHARGES - MEDICAL OXYGEN 'A' TYPE", "part": "", "group": "CYLINDER HANDLING CHARGES", "base": "CUM", "alt": "Nos", "alt_per": 0.75, "hsn": "", "gst": 18, "desc": ""},

    # --- Liquid (bulk) products (from the WhatsApp item-master screenshots) ---
    {"name": "(166) LIQUID OXYGEN MBC/PCC -CBM", "part": "T01MBC0166", "group": "INDUSTRIAL OXYGEN - CBM", "base": "CUM", "alt": "LTR", "alt_per": 0.877, "hsn": "28044090", "gst": 18, "desc": ""},
    {"name": "(100) LIQUID NITROGEN", "part": "T02LIN0100", "group": "LIQUID NITROGEN", "base": "CUM", "alt": None, "alt_per": None, "hsn": "28043000", "gst": 18, "desc": "LIQUID NITROGEN"},
    {"name": "(098) LIQUID OXYGEN", "part": "T01LOX0098", "group": "LIQUID OXYGEN", "base": "CUM", "alt": None, "alt_per": None, "hsn": "28044090", "gst": 18, "desc": "LIQUID OXYGEN"},
]

APPL = "\x04 Applicable"   # Tally list-value marker (shows as the diamond in the UI)
ANY = "\x04 Any"


def _unit_xml(name):
    return (
        '<TALLYMESSAGE xmlns:UDF="TallyUDF">'
        f'<UNIT NAME="{escape(name)}" ACTION="Create">'
        f'<NAME>{escape(name)}</NAME>'
        '<ISSIMPLEUNIT>Yes</ISSIMPLEUNIT>'
        '<DECIMALPLACES>3</DECIMALPLACES>'
        '</UNIT></TALLYMESSAGE>'
    )


def _group_xml(name):
    return (
        '<TALLYMESSAGE xmlns:UDF="TallyUDF">'
        f'<STOCKGROUP NAME="{escape(name)}" ACTION="Create">'
        f'<NAME>{escape(name)}</NAME>'
        '<PARENT/>'
        '<ISADDABLE>Yes</ISADDABLE>'
        '</STOCKGROUP></TALLYMESSAGE>'
    )


def _gst_details_xml(hsn, gst):
    half = gst / 2.0
    rates = [("CGST", half), ("SGST/UTGST", half), ("IGST", gst), ("Cess", None)]
    rate_xml = ""
    for head, val in rates:
        rate_xml += (
            '<RATEDETAILS.LIST>'
            f'<GSTRATEDUTYHEAD>{head}</GSTRATEDUTYHEAD>'
            '<GSTRATEVALUATIONTYPE>&#4; Based on Value</GSTRATEVALUATIONTYPE>'
            + (f'<GSTRATE>{val:g}</GSTRATE>' if val is not None else '')
            + '</RATEDETAILS.LIST>'
        )
    return (
        '<GSTDETAILS.LIST>'
        '<APPLICABLEFROM>20170701</APPLICABLEFROM>'
        '<CALCULATIONTYPE>&#4; On Value</CALCULATIONTYPE>'
        f'<HSNCODE>{escape(hsn)}</HSNCODE>'
        '<TAXABILITY>&#4; Taxable</TAXABILITY>'
        '<ISREVERSECHARGEAPPLICABLE>No</ISREVERSECHARGEAPPLICABLE>'
        '<ISNONGSTGOODS>No</ISNONGSTGOODS>'
        '<GSTCALCSLABONMRP>No</GSTCALCSLABONMRP>'
        '<ISGSTCALCONMRP>No</ISGSTCALCONMRP>'
        '<STATEWISEDETAILS.LIST>'
        f'<STATENAME>{ANY}</STATENAME>'
        f'{rate_xml}'
        '</STATEWISEDETAILS.LIST>'
        '</GSTDETAILS.LIST>'
    )


def _item_xml(it):
    x = [
        '<TALLYMESSAGE xmlns:UDF="TallyUDF">',
        f'<STOCKITEM NAME="{escape(it["name"])}" ACTION="Create">',
        f'<NAME>{escape(it["name"])}</NAME>',
        f'<PARENT>{escape(it["group"])}</PARENT>',
        '<GSTAPPLICABLE>' + APPL + '</GSTAPPLICABLE>',
        '<GSTTYPEOFSUPPLY>Goods</GSTTYPEOFSUPPLY>',
        f'<BASEUNITS>{escape(it["base"])}</BASEUNITS>',
    ]
    # NOTE: Part No. intentionally NOT emitted - Tally shows it as a search alias
    # in the stock-item list, which clutters the list with the M.../T... codes.
    if it.get("desc"):
        x.append(f'<DESCRIPTION>{escape(it["desc"])}</DESCRIPTION>')
    if it.get("alt"):
        # Tally relationship: 1 <ADDITIONALUNITS> = <CONVERSION> <BASEUNITS>
        x.append(f'<ADDITIONALUNITS>{escape(it["alt"])}</ADDITIONALUNITS>')
        x.append('<DENOMINATOR>1</DENOMINATOR>')
        x.append(f'<CONVERSION>{it["alt_per"]:g}</CONVERSION>')
    if it.get("hsn"):
        x.append(f'<HSNCODE>{escape(it["hsn"])}</HSNCODE>')
    x.append(_gst_details_xml(it.get("hsn", ""), it["gst"]))
    x.append('</STOCKITEM></TALLYMESSAGE>')
    return "".join(x)


def _item_strip_partno_xml(it):
    """ALTER an existing item so only its primary name remains (removes the Part No. alias)."""
    nm = escape(it["name"])
    return (
        '<TALLYMESSAGE xmlns:UDF="TallyUDF">'
        f'<STOCKITEM NAME="{nm}" ACTION="Alter">'
        f'<NAME.LIST><NAME>{nm}</NAME></NAME.LIST>'
        '<PARTNO> </PARTNO>'
        '</STOCKITEM></TALLYMESSAGE>'
    )


def _envelope(messages):
    """Wrap a list of <TALLYMESSAGE> strings into a full Import Data (All Masters) envelope."""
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


def build_import_xml(items):
    """Single-envelope build (kept for --dry-run preview)."""
    return _envelope([_unit_xml(u) for u in UNITS]
                     + [_group_xml(g) for g in GROUPS]
                     + [_item_xml(it) for it in items])


def _norm(s):
    return " ".join((s or "").split()).strip().lower()


def main():
    dry = "--dry-run" in sys.argv
    fix_partno = "--fix-partno" in sys.argv
    print(f"Target company: {COMPANY}")
    print(f"Tally URL     : {config.TALLY_URL}")

    if fix_partno:
        items_with_part = [it for it in ITEMS if it.get("part")]
        print(f"Stripping Part No. alias from {len(items_with_part)} items...")
        resp = tally_client.send_request(
            _envelope([_item_strip_partno_xml(it) for it in items_with_part]),
            config.TALLY_URL, timeout=120,
        )
        altered = re.search(r"<ALTERED>(.*?)</ALTERED>", resp, re.IGNORECASE | re.DOTALL)
        print("ALTERED =", altered.group(1).strip() if altered else "?")
        for e in re.findall(r"<LINEERROR>(.*?)</LINEERROR>", resp, re.IGNORECASE | re.DOTALL)[:50]:
            print("  !", e.strip())
        return

    # Idempotency: skip stock items that already exist in Tally
    existing = set()
    try:
        for si in tally_api.get_stock_items(COMPANY, config.TALLY_URL):
            nm = si.get("NAME") or si.get("name")
            if nm:
                existing.add(_norm(nm))
        print(f"Existing stock items in Tally: {len(existing)}")
    except Exception as e:
        print(f"(could not list existing stock items, will attempt all): {e}")

    todo = [it for it in ITEMS if _norm(it["name"]) not in existing]
    skipped = len(ITEMS) - len(todo)
    print(f"To create: {len(todo)}  |  already present (skipped): {skipped}")

    if dry:
        print("----- DRY RUN: import XML below -----")
        print(build_import_xml(todo))
        return

    def _send(label, messages):
        if not messages:
            return
        resp = tally_client.send_request(_envelope(messages), config.TALLY_URL, timeout=120)

        def _tag(name):
            m = re.search(rf"<{name}>(.*?)</{name}>", resp, re.IGNORECASE | re.DOTALL)
            return m.group(1).strip() if m else "?"

        created, altered, errs, exc = _tag("CREATED"), _tag("ALTERED"), _tag("ERRORS"), _tag("EXCEPTIONS")
        print(f"[{label}] created={created} altered={altered} errors={errs} exceptions={exc}")
        for e in re.findall(r"<LINEERROR>(.*?)</LINEERROR>", resp, re.IGNORECASE | re.DOTALL)[:50]:
            print("    !", e.strip())

    # Units (CUM / LTR / Nos) are created manually in the Tally GUI - CBM/LTR are
    # reserved UQC symbols the gateway cannot create. We import groups + items only.
    _send("groups", [_group_xml(g) for g in GROUPS])
    # Phase 3: stock items
    if todo:
        _send("items", [_item_xml(it) for it in todo])
    else:
        print("No new stock items to create.")


if __name__ == "__main__":
    main()
