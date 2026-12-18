import logging
import os
import re
import time
import threading
from datetime import datetime, timedelta
from typing import Any, List, Dict, Optional

import requests
import xml.etree.ElementTree as ET

DEFAULT_URL = "http://localhost:9000/"
logger = logging.getLogger(__name__)


# Matches the number immediately before the "Nos" unit in a Tally quantity string.
# Tally exports dual-unit quantities as a compound "<main unit> = <alternate unit>",
# and the cylinder count (Nos) may sit on EITHER side, e.g.
#   "28.400 CUM = 4.000 Nos" -> 4.0   (Nos is the alternate/secondary side)
#   "3.000 Nos = 4.500 CUB"  -> 3.0   (Nos is the main side)
#   "14 Nos"                 -> 14.0
#   "20 CUM" / "250 LTR"     -> None  (no Nos -> not a counted item)
_NOS_QTY_RE = re.compile(r'(\d[\d,]*(?:\.\d+)?)\s*Nos\b', re.IGNORECASE)
# Cylinder count encoded in the per-line "Description of Goods", e.g.
#   "04 CYL X 7.1 =28.4 CBM" -> 4 ,  "86CYL X 1.5 = 129 CUB" -> 86 ,
#   "05CYL X 17.1 CBM = 85.5 CBM" -> 5. A leading number before CYL/CYLINDER.
# NOTE: "KRR CYL 535191" has no number BEFORE "CYL" so it never false-matches.
_NOS_CYL_RE = re.compile(r'(\d[\d,]*(?:\.\d+)?)\s*CYL(?:INDER)?S?\b', re.IGNORECASE)


def _nos_in(part: str) -> Optional[float]:
    m = _NOS_QTY_RE.search(part or '')
    if not m:
        return None
    try:
        return float(m.group(1).replace(',', ''))
    except (TypeError, ValueError):
        return None


def _cyl_count_in(text: str) -> Optional[float]:
    m = _NOS_CYL_RE.search(text or '')
    if not m:
        return None
    try:
        return float(m.group(1).replace(',', ''))
    except (TypeError, ValueError):
        return None


def extract_nos_quantity(qty_str: Optional[str], description: Optional[str] = None) -> Optional[float]:
    """Return the Nos (piece/cylinder count) for a Tally line, or None if absent.

    Priority:
      1. MAIN quantity in Nos (part before "=").
      2. SECONDARY/alternate quantity in Nos (part after "=").
      3. FALLBACK: the leading "<N> CYL" cylinder count in the per-line Description of
         Goods (`description`), for vouchers where Tally omits the Nos alternate unit and
         only the description carries the count (e.g. "04 CYL X 7.1 =28.4 CBM" -> 4).
    """
    if qty_str:
        main, _, secondary = str(qty_str).partition('=')
        nos = _nos_in(main)              # main quantity first
        if nos is None:
            nos = _nos_in(secondary)     # else the secondary/alternate quantity
        if nos is not None:
            return nos
    # Last resort: pull the cylinder count from the description text.
    return _cyl_count_in(description)

# Global lock to serialize all Tally requests.
# Tally ERP9's XML API cannot handle concurrent connections and crashes with
# "Software Exception c0000005 (Memory Access Violation)" when multiple
# requests arrive simultaneously (e.g. from automation threads).
_tally_lock = threading.Lock()

# Cooldown in seconds between consecutive Tally requests.
# Tally needs time to free memory between requests, especially on remote access.
# CRITICAL: DO NOT REDUCE THIS VALUE!
# On 8GB RAM systems, reducing cooldown causes "c0000005 Memory Access Violation" crashes.
# 10 seconds is the MINIMUM safe interval for remote Tally access.
def _read_tally_cooldown() -> float:
    raw = os.getenv("TALLY_REQUEST_COOLDOWN", "").strip()
    if not raw:
        return 10.0
    try:
        value = float(raw)
    except ValueError:
        return 10.0
    return max(10.0, value)

_TALLY_REQUEST_COOLDOWN = _read_tally_cooldown()

def send_request(xml_request: str, url: Optional[str] = None, timeout: int = 60) -> str:
    """Send request to Tally with cooldown period to prevent crashes"""
    target = (url or DEFAULT_URL).rstrip("/")
    headers = {
        "Content-Type": "text/xml; charset=utf-8",
        "Connection": "close",  # Properly close connection after each request
    }

    logger.debug("Tally request URL=%s headers=%s xml=%s", target, headers, xml_request)
    
    # Serialize all Tally requests with global lock
    with _tally_lock:
        try:
            resp = requests.post(
                target,
                data=xml_request.encode("utf-8"),
                headers=headers,
                timeout=timeout,
            )
            logger.debug("Tally response status=%s body=%s", resp.status_code, (resp.text or "")[:5000])
            resp.raise_for_status()
            return resp.text
        except requests.RequestException:
            logger.exception("Tally HTTP request failed for URL=%s", target)
            raise
        finally:
            # Give Tally time to free memory before the next request.
            # Without this cooldown, rapid consecutive requests cause
            # c0000005 Memory Access Violation on the Tally server.
            time.sleep(_TALLY_REQUEST_COOLDOWN)


def parse_companies(response_xml: str) -> List[Dict]:
    """
    Parse a Tally response and return a list of company dicts with at least 'name'.
    This parser is resilient to several XML shapes (COMPANY, COMPANYNAME, NAME).
    """
    companies = []
    try:
        root = ET.fromstring(response_xml)
    except ET.ParseError:
        logger.exception("Failed to parse companies XML response")
        return companies

    # Try to find company names in the TallyPrime specific response structure
    for collection in root.findall(".//COLLECTION[@NAME='List of Companies']"):
        for name_node in collection.findall("NATIVEMETHOD"):
            if name_node.text:
                companies.append({"name": name_node.text.strip()})

    if not companies:
        # Try common shapes (fallback for older Tally versions or different request types)
        for comp in root.findall(".//COMPANY"):
            name = comp.findtext("NAME") or comp.findtext("COMPANYNAME") or comp.findtext("DSPNAME") or comp.findtext("MAILINGNAME")
            if name:
                companies.append({"name": name.strip()})

    if not companies:
        for node in root.findall(".//COMPANYNAME"):
            if node.text:
                companies.append({"name": node.text.strip()})

    if not companies:
        for node in root.findall(".//DSPNAME"):
            if node.text:
                companies.append({"name": node.text.strip()})

    if not companies:
        for node in root.findall(".//MAILINGNAME"):
            if node.text:
                companies.append({"name": node.text.strip()})

    if not companies:
        # last-resort: any NAME fields under TDLMESSAGE
        for node in root.findall(".//NAME"):
            if node.text:
                companies.append({"name": node.text.strip()})

    return companies


def get_companies(url: Optional[str] = None):
    xml = """
<ENVELOPE>
  <HEADER>
    <VERSION>1</VERSION>
    <TALLYREQUEST>Export</TALLYREQUEST>
    <TYPE>Collection</TYPE>
    <ID>List of Companies</ID>
  </HEADER>
  <BODY>
    <DESC>
      <STATICVARIABLES>
        <SVIsSimpleCompany>No</SVIsSimpleCompany>
      </STATICVARIABLES>
      <TDL>
        <TDLMESSAGE>
          <COLLECTION ISMODIFY="No" ISFIXED="No" ISINITIALIZE="Yes" ISOPTION="No" ISINTERNAL="No" NAME="List of Companies">
            <TYPE>Company</TYPE>
            <NATIVEMETHOD>Name</NATIVEMETHOD>
          </COLLECTION>
        </TDLMESSAGE>
      </TDL>
    </DESC>
  </BODY>
</ENVELOPE>
"""
    resp = send_request(xml, url)
    # print(resp)  # Disabled for cleaner logs
    return parse_companies(resp)



def _clean_invalid_char_refs(xml_text: str) -> str:
    """
    Sanitize malformed XML snippets returned by Tally so ElementTree can parse.
    - Drop numeric entities below 32 except whitespace
    - Escape bare '&' that are not valid entities
    - Remove raw control chars below 32 except tab/newline/carriage-return
    - Drop namespace-like prefixes from tags/attributes when xmlns is missing
      (for example UDF:USERDESCRIPTION), which causes "unbound prefix".
    """
    def repl(match):
        value = int(match.group(1))
        return "" if (value < 32 and value not in (9, 10, 13)) else match.group(0)
    cleaned = re.sub(r"&#(\d+);", repl, xml_text)
    cleaned = re.sub(
        r"&(?!#\d+;|#x[0-9A-Fa-f]+;|[A-Za-z][A-Za-z0-9._:-]*;)",
        "&amp;",
        cleaned,
    )
    cleaned = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F]", "", cleaned)
    # Tally can return prefixed tags/attrs (UDF:*) without xmlns declarations.
    # ElementTree rejects these with "unbound prefix", so strip the prefix.
    cleaned = re.sub(
        r"(<\/?)([A-Za-z_][\w.-]*):([A-Za-z_][\w.-]*)([^>]*>)",
        r"\1\3\4",
        cleaned,
    )
    cleaned = re.sub(
        r"(\s)([A-Za-z_][\w.-]*):([A-Za-z_][\w.-]*)(=)",
        r"\1\3\4",
        cleaned,
    )
    return cleaned



def get_sales_voucher_types(company_name: str, url: Optional[str] = None) -> List[str]:
    """
    Return all active voucher type names whose parent/base type is Sales.
    Supports custom sales voucher types like IO-, HO - SALES, CASH SALES.
    """
    xml = f"""
<ENVELOPE>
  <HEADER>
    <VERSION>1</VERSION>
    <TALLYREQUEST>Export</TALLYREQUEST>
    <TYPE>Collection</TYPE>
    <ID>VoucherTypeList</ID>
  </HEADER>
  <BODY>
    <DESC>
      <STATICVARIABLES>
        <SVCURRENTCOMPANY>{company_name}</SVCURRENTCOMPANY>
      </STATICVARIABLES>
      <TDL>
        <TDLMESSAGE>
          <COLLECTION ISMODIFY="No" NAME="VoucherTypeList">
            <TYPE>VoucherType</TYPE>
            <NATIVEMETHOD>Name</NATIVEMETHOD>
            <NATIVEMETHOD>Parent</NATIVEMETHOD>
            <NATIVEMETHOD>IsActive</NATIVEMETHOD>
          </COLLECTION>
        </TDLMESSAGE>
      </TDL>
    </DESC>
  </BODY>
</ENVELOPE>
"""
    resp = send_request(xml, url)
    root = ET.fromstring(_clean_invalid_char_refs(resp))

    voucher_types: List[str] = []
    for vt in root.findall(".//VOUCHERTYPE"):
        name = (vt.get("NAME") or "").strip()
        parent = (vt.findtext("PARENT") or "").strip()
        is_active = (vt.findtext("ISACTIVE") or "Yes").strip()

        if not name:
            continue
        if parent.lower() != "sales":
            continue
        if is_active.lower() == "no":
            continue
        voucher_types.append(name)

    # Preserve order while removing duplicates.
    deduped: List[str] = []
    seen = set()
    for name in voucher_types:
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(name)
    return deduped


# Cache of delivery voucher-type names per company (parent-based master lookup).
# Voucher types change rarely; the DC fetch runs every ~10s, so cache for a few
# minutes to avoid hitting the Tally voucher-type master on every cycle.
_DELIVERY_VCHTYPE_CACHE: Dict[str, Any] = {}
_DELIVERY_VCHTYPE_CACHE_TTL = 300.0  # seconds


def get_delivery_voucher_types_cached(company_name: str, url: Optional[str] = None) -> List[str]:
    """TTL-cached wrapper around get_delivery_voucher_types (keyed by company)."""
    key = (company_name or "").strip().lower()
    now = time.time()
    cached = _DELIVERY_VCHTYPE_CACHE.get(key)
    if cached and (now - cached[0]) < _DELIVERY_VCHTYPE_CACHE_TTL:
        return cached[1]
    types = get_delivery_voucher_types(company_name, url)
    # Only cache non-empty results so a transient Tally error doesn't pin an empty list.
    if types:
        _DELIVERY_VCHTYPE_CACHE[key] = (now, types)
    return types


def get_delivery_voucher_types(company_name: str, url: Optional[str] = None) -> List[str]:
    """
    Return active voucher type names that likely represent Delivery Notes / Challans.
    Supports custom delivery voucher types whose name or parent mentions delivery/challan/DC.
    """
    xml = f"""
<ENVELOPE>
  <HEADER>
    <VERSION>1</VERSION>
    <TALLYREQUEST>Export</TALLYREQUEST>
    <TYPE>Collection</TYPE>
    <ID>VoucherTypeList</ID>
  </HEADER>
  <BODY>
    <DESC>
      <STATICVARIABLES>
        <SVCURRENTCOMPANY>{company_name}</SVCURRENTCOMPANY>
      </STATICVARIABLES>
      <TDL>
        <TDLMESSAGE>
          <COLLECTION ISMODIFY="No" NAME="VoucherTypeList">
            <TYPE>VoucherType</TYPE>
            <NATIVEMETHOD>Name</NATIVEMETHOD>
            <NATIVEMETHOD>Parent</NATIVEMETHOD>
            <NATIVEMETHOD>ReservedName</NATIVEMETHOD>
            <NATIVEMETHOD>IsActive</NATIVEMETHOD>
          </COLLECTION>
        </TDLMESSAGE>
      </TDL>
    </DESC>
  </BODY>
</ENVELOPE>
"""
    resp = send_request(xml, url)
    root = ET.fromstring(_clean_invalid_char_refs(resp))

    voucher_types: List[str] = []
    for vt in root.findall(".//VOUCHERTYPE"):
        name = (vt.get("NAME") or "").strip()
        parent = (vt.findtext("PARENT") or "").strip()
        reserved_name = (vt.findtext("RESERVEDNAME") or "").strip()
        is_active = (vt.findtext("ISACTIVE") or "Yes").strip()

        if not name:
            continue
        if is_active.lower() == "no":
            continue

        haystack = " ".join(part for part in (name, parent, reserved_name) if part).lower()
        if not haystack:
            continue

        if (
            parent.lower() == "delivery note"
            or "delivery" in haystack
            or "delivary" in haystack
            or "challan" in haystack
            or re.search(r"\bdc\b", haystack)
        ):
            voucher_types.append(name)

    deduped: List[str] = []
    seen = set()
    for name in voucher_types:
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(name)
    return deduped


def parse_ledgers(response_xml: str):
    ledgers = []
    root = ET.fromstring(_clean_invalid_char_refs(response_xml))

    # Parse from Collection-based response (current Tally format)
    for collection in root.findall(".//COLLECTION"):
        for ledger in collection:
            if ledger.tag == "LEDGER":
                data = {}

                # Extract the NAME attribute from the LEDGER element
                ledger_name = ledger.get("NAME", "")
                if ledger_name:
                    data["NAME"] = ledger_name

                # Extract StateName and CountryName directly from the ledger element
                state_name = ledger.findtext("STATENAME")
                if state_name:
                    data["STATENAME"] = state_name.strip()
                country_name = ledger.findtext("COUNTRYNAME")
                if country_name:
                    data["COUNTRYNAME"] = country_name.strip()

                for child in ledger:
                    if child.tag.endswith(".LIST"):
                        continue
                    # Handle special character encoding in PARENT
                    if child.tag == "PARENT" and child.text:
                        # Clean up special characters like &#4;
                        cleaned_text = child.text.replace('&#4;', '').strip()
                        data[child.tag.upper()] = cleaned_text
                    else:
                        data[child.tag.upper()] = (child.text or "").strip()

                # Handle addresses
                address_blocks = []
                for addr_list in ledger.findall("ADDRESS.LIST"):
                    lines = [a.text.strip() for a in addr_list.findall("ADDRESS") if a.text]
                    if lines:
                        address_blocks.append(", ".join(lines))

                if address_blocks:
                    data["ADDRESSES"] = address_blocks

                ledgers.append(data)

    # Fallback: try old format if no ledgers found
    if not ledgers:
        for ledger in root.findall(".//LEDGER"):
            data = {}

            # Extract the NAME attribute from the LEDGER element
            ledger_name = ledger.get("NAME", "")
            if ledger_name:
                data["NAME"] = ledger_name

            for child in ledger:
                if child.tag.endswith(".LIST"):
                    continue
                data[child.tag.upper()] = (child.text or "").strip()

            # Correct way to read addresses
            address_blocks = []
            for addr_list in ledger.findall("ADDRESS.LIST"):
                lines = [a.text.strip() for a in addr_list.findall("ADDRESS") if a.text]
                if lines:
                    address_blocks.append(", ".join(lines))

            if address_blocks:
                data["ADDRESSES"] = address_blocks

            ledgers.append(data)

    return ledgers



def get_sundry_debtors(company_name: str, url: Optional[str] = None, group_name: str = "Sundry Debtors"):
    """Fetch only Sundry Debtors ledgers (including sub-groups) from Tally.
    Uses CHILDOF + BELONGSTO to filter at Tally level â€” much more efficient
    than fetching all ledgers and filtering in Python."""
    from xml.sax.saxutils import escape as xml_escape
    safe_company = xml_escape(company_name)
    safe_group = xml_escape(group_name or "Sundry Debtors")
    xml = f"""
<ENVELOPE>
  <HEADER>
    <VERSION>1</VERSION>
    <TALLYREQUEST>Export</TALLYREQUEST>
    <TYPE>Collection</TYPE>
    <ID>SundryDebtorLedgers</ID>
  </HEADER>
  <BODY>
    <DESC>
      <STATICVARIABLES>
        <SVCURRENTCOMPANY>{safe_company}</SVCURRENTCOMPANY>
      </STATICVARIABLES>
      <TDL>
        <TDLMESSAGE>
          <COLLECTION ISMODIFY="No" ISFIXED="No" ISINITIALIZE="Yes" ISOPTION="No" ISINTERNAL="No" NAME="SundryDebtorLedgers">
            <TYPE>Ledger</TYPE>
            <CHILDOF>{safe_group}</CHILDOF>
            <BELONGSTO>Yes</BELONGSTO>
            <NATIVEMETHOD>*</NATIVEMETHOD>
          </COLLECTION>
        </TDLMESSAGE>
      </TDL>
    </DESC>
  </BODY>
</ENVELOPE>
"""
    resp = send_request(xml, url)
    return parse_ledgers_full(resp)


def get_ledgers(company_name: str, url: Optional[str] = None):
    """Fetch all ledgers with FULL details in one request (like get_stock_items)"""
    xml = f"""
<ENVELOPE>
  <HEADER>
    <VERSION>1</VERSION>
    <TALLYREQUEST>Export</TALLYREQUEST>
    <TYPE>Collection</TYPE>
    <ID>Ledger</ID>
  </HEADER>
  <BODY>
    <DESC>
      <STATICVARIABLES>
        <SVCURRENTCOMPANY>{company_name}</SVCURRENTCOMPANY>
      </STATICVARIABLES>
      <TDL>
        <TDLMESSAGE>
          <COLLECTION ISMODIFY="No" ISFIXED="No" ISINITIALIZE="Yes" ISOPTION="No" ISINTERNAL="No" NAME="Ledger">
            <TYPE>Ledger</TYPE>
            <NATIVEMETHOD>*</NATIVEMETHOD>
          </COLLECTION>
        </TDLMESSAGE>
      </TDL>
    </DESC>
  </BODY>
</ENVELOPE>
"""
    resp = send_request(xml, url)
    return parse_ledgers_full(resp)


def parse_stock_items(response_xml: str):
    items = []
    root = ET.fromstring(_clean_invalid_char_refs(response_xml))

    def parse_list_element(element):
        entries = []
        child_lists = [c for c in element if c.tag.endswith(".LIST")]
        if child_lists:
            for child in child_lists:
                data = {}
                for sub in child:
                    if sub.tag.endswith(".LIST"):
                        continue
                    data[sub.tag.upper()] = (sub.text or "").strip()
                if data:
                    entries.append(data)
            return entries
        data = {}
        for sub in element:
            if sub.tag.endswith(".LIST"):
                continue
            data[sub.tag.upper()] = (sub.text or "").strip()
        return [data] if data else []

    for collection in root.findall(".//COLLECTION"):
        for stock in collection:
            if stock.tag == "STOCKITEM":
                data = {}
                item_name = stock.get("NAME", "")
                if item_name:
                    data["NAME"] = item_name

                for child in stock:
                    if child.tag.endswith(".LIST"):
                        tag_upper = child.tag.upper()
                        if "ADDITIONALUNITS" in tag_upper or "ALTERNATE" in tag_upper or "ALTUNITS" in tag_upper:
                            data["ALT_UNITS"] = parse_list_element(child)
                        continue
                    data[child.tag.upper()] = (child.text or "").strip()

                items.append(data)

    if not items:
        for stock in root.findall(".//STOCKITEM"):
            data = {}
            item_name = stock.get("NAME", "")
            if item_name:
                data["NAME"] = item_name
            for child in stock:
                if child.tag.endswith(".LIST"):
                    tag_upper = child.tag.upper()
                    if "ADDITIONALUNITS" in tag_upper or "ALTERNATE" in tag_upper or "ALTUNITS" in tag_upper:
                        data["ALT_UNITS"] = parse_list_element(child)
                    continue
                data[child.tag.upper()] = (child.text or "").strip()
            items.append(data)

    return items


def parse_stock_items_full(response_xml: str) -> List[Dict]:
    """
    Parse stock item response with ALL fields including nested lists like:
    - HSNDETAILS.LIST (for HSN code)
    - GSTDETAILS.LIST > STATEWISEDETAILS.LIST > RATEDETAILS.LIST (for GST rates)
    - ALTERNATEUNITS.LIST (for unit conversion)
    """
    items = []
    root = ET.fromstring(_clean_invalid_char_refs(response_xml))

    def _parse_rate_value(raw_value) -> Optional[float]:
        if raw_value is None:
            return None
        text = str(raw_value).strip()
        if not text:
            return None
        text = text.replace(",", "")
        try:
            return float(text)
        except (TypeError, ValueError):
            match = re.search(r"-?\d+(?:\.\d+)?", text)
            if match:
                try:
                    return float(match.group(0))
                except (TypeError, ValueError):
                    return None
        return None

    def _assign_higher_rate(target: Dict, key: str, rate_val: Optional[float]) -> None:
        if rate_val is None:
            return
        current = target.get(key)
        if current is None or rate_val > current:
            target[key] = rate_val

    def _extract_hsn_and_gst(data: Dict) -> None:
        if "HSNDETAILS_LIST" in data and data["HSNDETAILS_LIST"]:
            hsn_detail = data["HSNDETAILS_LIST"][0]
            if "HSNCODE" in hsn_detail:
                data["HSNCODE"] = hsn_detail["HSNCODE"]

        gst_details = data.get("GSTDETAILS_LIST")
        if not gst_details:
            return

        for gst_detail in gst_details:
            state_details = gst_detail.get("STATEWISEDETAILS_LIST") or []
            for state_detail in state_details:
                for rate_detail in state_detail.get("RATEDETAILS_LIST") or []:
                    duty_head = (rate_detail.get("GSTRATEDUTYHEAD", "") or "").upper()
                    rate_val = _parse_rate_value(rate_detail.get("GSTRATE"))
                    if rate_val is None:
                        continue
                    if "IGST" in duty_head:
                        _assign_higher_rate(data, "IGST_RATE", rate_val)
                    elif "CGST" in duty_head:
                        _assign_higher_rate(data, "CGST_RATE", rate_val)
                    elif "SGST" in duty_head or "UTGST" in duty_head:
                        _assign_higher_rate(data, "SGST_RATE", rate_val)

        if "CGST_RATE" in data and "SGST_RATE" in data and "IGST_RATE" not in data:
            data["IGST_RATE"] = data["CGST_RATE"] + data["SGST_RATE"]
        if "IGST_RATE" in data and "CGST_RATE" not in data:
            data["CGST_RATE"] = data["IGST_RATE"] / 2
            data["SGST_RATE"] = data["IGST_RATE"] / 2
        if "IGST_RATE" in data:
            data["GST_RATE"] = data["IGST_RATE"]

    def parse_nested_lists(element, depth=0):
        """Recursively parse nested .LIST elements."""
        result = {}
        for child in element:
            tag = child.tag.upper()
            if child.tag.endswith(".LIST"):
                # Parse child lists recursively
                list_name = tag.replace(".LIST", "_LIST")
                if list_name not in result:
                    result[list_name] = []
                list_item = parse_nested_lists(child, depth + 1)
                if list_item:
                    result[list_name].append(list_item)
            else:
                # Simple element
                result[tag] = (child.text or "").strip()
        return result

    # Find STOCKITEM elements
    for collection in root.findall(".//COLLECTION"):
        for stock in collection:
            if stock.tag == "STOCKITEM":
                data = {}
                item_name = stock.get("NAME", "")
                if item_name:
                    data["NAME"] = item_name

                # Parse all children including nested lists
                for child in stock:
                    tag = child.tag.upper()
                    if child.tag.endswith(".LIST"):
                        list_name = tag.replace(".LIST", "_LIST")
                        if list_name not in data:
                            data[list_name] = []
                        list_item = parse_nested_lists(child)
                        if list_item:
                            data[list_name].append(list_item)
                    else:
                        data[tag] = (child.text or "").strip()

                _extract_hsn_and_gst(data)

                # Extract conversion info from ALTERNATEUNITS_LIST
                if "ALTERNATEUNITS_LIST" in data and data["ALTERNATEUNITS_LIST"]:
                    alt_unit = data["ALTERNATEUNITS_LIST"][0]
                    data["ALTERNATE_UNIT"] = alt_unit.get("ALTERNATEUNIT", "")
                    data["CONVERSION"] = alt_unit.get("CONVERSION", "")

                items.append(data)

    # Fallback: direct STOCKITEM search
    if not items:
        for stock in root.findall(".//STOCKITEM"):
            data = {}
            item_name = stock.get("NAME", "")
            if item_name:
                data["NAME"] = item_name

            for child in stock:
                tag = child.tag.upper()
                if child.tag.endswith(".LIST"):
                    list_name = tag.replace(".LIST", "_LIST")
                    if list_name not in data:
                        data[list_name] = []
                    list_item = parse_nested_lists(child)
                    if list_item:
                        data[list_name].append(list_item)
                else:
                    data[tag] = (child.text or "").strip()

            _extract_hsn_and_gst(data)

            # Extract conversion info
            if "ALTERNATEUNITS_LIST" in data and data["ALTERNATEUNITS_LIST"]:
                alt_unit = data["ALTERNATEUNITS_LIST"][0]
                data["ALTERNATE_UNIT"] = alt_unit.get("ALTERNATEUNIT", "")
                data["CONVERSION"] = alt_unit.get("CONVERSION", "")

            items.append(data)

    return items


def get_stock_items(company_name: str, url: Optional[str] = None):
    from xml.sax.saxutils import escape as xml_escape
    safe_company = xml_escape(company_name)
    logger.info(f"[get_stock_items] Requesting stock items for company: '{company_name}'")
    xml = f"""
<ENVELOPE>
  <HEADER>
    <VERSION>1</VERSION>
    <TALLYREQUEST>Export</TALLYREQUEST>
    <TYPE>Collection</TYPE>
    <ID>StockItem</ID>
  </HEADER>
  <BODY>
    <DESC>
      <STATICVARIABLES>
        <SVCURRENTCOMPANY>{safe_company}</SVCURRENTCOMPANY>
      </STATICVARIABLES>
      <TDL>
        <TDLMESSAGE>
          <COLLECTION ISMODIFY="No" ISFIXED="No" ISINITIALIZE="Yes" ISOPTION="No" ISINTERNAL="No" NAME="StockItem">
            <TYPE>StockItem</TYPE>
            <NATIVEMETHOD>*</NATIVEMETHOD>
          </COLLECTION>
        </TDLMESSAGE>
      </TDL>
    </DESC>
  </BODY>
</ENVELOPE>
"""
    resp = send_request(xml, url)
    items = parse_stock_items_full(resp)
    logger.info(f"[get_stock_items] Got {len(items)} stock items from '{company_name}'")
    return items



def parse_delivery_notes(response_xml: str):
    vouchers = []
    root = ET.fromstring(_clean_invalid_char_refs(response_xml))
    for voucher in root.findall(".//VOUCHER"):
        # Skip count-only <VOUCHER>N</VOUCHER> elements from <CMPINFO> â€” they have no child elements
        if not list(voucher):
            continue
        data = {}
        for attr_key, attr_val in voucher.attrib.items():
            if attr_key and attr_val:
                data[attr_key.upper()] = str(attr_val).strip()
        for child in voucher:
            if child.tag.endswith(".LIST"):
                continue
            key = child.tag.upper()
            if key.startswith("TEMP"):
                continue
            val = (child.text or "").strip()
            if val:
                data[key] = val

        def first_text(names):
            for name in names:
                val = voucher.findtext(f".//{name}")
                if val:
                    return val.strip()
            return ""

        for key, names in [
            ("DATE", ["DATE", "VOUCHERDATE", "DSPVCHDATE"]),
            ("VOUCHERNUMBER", ["VOUCHERNUMBER", "VCHNUMBER", "VOUCHERNO", "VCHNO", "NUMBER", "DSPVCHNO", "DSPVCHNUMBER"]),
            ("PARTYLEDGERNAME", ["PARTYLEDGERNAME", "PARTYNAME"]),
            ("REFERENCE", ["REFERENCE", "VOUCHERREFERENCE"]),
        ]:
            if not data.get(key):
                val = first_text(names)
                if val:
                    data[key] = val

        data["INVENTORY"] = []
        basic_user_description = (voucher.findtext(".//BASICUSERDESCRIPTION") or "").strip()
        if basic_user_description:
            data["BASICUSERDESCRIPTION"] = basic_user_description
        # DCs carry items in (ALL)INVENTORYENTRIES.LIST; SALES invoices carry them in
        # INVENTORYALLOCATIONS.LIST (nested in the sales ledger entry). Read all three so the
        # Day Book export of sales invoices yields line items (else they're skipped as "no items").
        for inv_tag in ["INVENTORYENTRIES.LIST", "ALLINVENTORYENTRIES.LIST", "INVENTORYALLOCATIONS.LIST"]:
            for inv in voucher.findall(f".//{inv_tag}"):
                item = {}
                for child in inv:
                    if child.tag.endswith(".LIST"):
                        continue
                    k = child.tag.upper()
                    if k.startswith("TEMP"):
                        continue
                    v = (child.text or "").strip()
                    if v:
                        item[k] = v

                # For Dissolved Acetylene, Tally often stores the intended qty
                # (e.g. "2 Nos") in BASICUSERDESCRIPTION instead of BILLEDQTY.
                # Copy it to item-level fields so fetch/save keeps the correct qty.
                stock_name = (item.get("STOCKITEMNAME") or item.get("ITEMNAME") or "").strip().lower()
                if "dissolved acetylene" in stock_name and basic_user_description:
                    if not item.get("NARRATION"):
                        item["NARRATION"] = basic_user_description
                    item["BILLEDQTY"] = basic_user_description
                    item["ACTUALQTY"] = basic_user_description

                # Extract GODOWNNAME from BATCHALLOCATIONS.LIST
                for batch in inv.findall(".//BATCHALLOCATIONS.LIST"):
                    godown = batch.findtext("GODOWNNAME")
                    if godown:
                        item["GODOWNNAME"] = godown.strip()
                        break

                # Capture the per-line "Description of Goods" text. Tally stores it
                # as one or more <BASICUSERDESCRIPTION.LIST><BASICUSERDESCRIPTION> blocks
                # inside the inventory line; the loop above skips *.LIST children, so
                # collect them here and join multiple lines with newlines.
                desc_lines = [
                    (e.text or "").strip()
                    for e in inv.findall(".//BASICUSERDESCRIPTION")
                    if (e.text or "").strip()
                ]
                if desc_lines:
                    item["DESCRIPTION"] = "\n".join(desc_lines)

                if item:
                    data["INVENTORY"].append(item)

        # Collect billing address lines if present (ADDRESS.LIST / BASICBUYERADDRESS.LIST)
        addresses = []
        for addr_list in voucher.findall(".//ADDRESS.LIST"):
            for addr in addr_list.findall("ADDRESS"):
                if addr.text:
                    addresses.append(addr.text.strip())
        if not addresses:
            for addr_list in voucher.findall(".//BASICBUYERADDRESS.LIST"):
                for addr in addr_list.findall("BASICBUYERADDRESS"):
                    if addr.text:
                        addresses.append(addr.text.strip())
        if addresses:
            data["ADDRESSES"] = addresses  # This is the billing address

        # Extract consignee (delivery) address from separate fields
        # These fields are used for "Ship To" / "Consignee" in Tally DC
        consignee_data = {}

        # Consignee name
        consignee_name = (
            voucher.findtext(".//CONSIGNEEMAILINGNAME") or
            voucher.findtext(".//BASICSHIPTONAME") or
            voucher.findtext(".//SHIPTONAME") or
            ""
        ).strip()
        if consignee_name:
            consignee_data["NAME"] = consignee_name

        # Consignee address lines - try multiple sources
        consignee_address = []

        # Try CONSIGNEEADDRESS.LIST first
        for addr_list in voucher.findall(".//CONSIGNEEADDRESS.LIST"):
            for addr in addr_list.findall("CONSIGNEEADDRESS"):
                if addr.text:
                    consignee_address.append(addr.text.strip())

        # Fallback to BASICSHIPTOADDRESS.LIST
        if not consignee_address:
            for addr_list in voucher.findall(".//BASICSHIPTOADDRESS.LIST"):
                for addr in addr_list.findall("BASICSHIPTOADDRESS"):
                    if addr.text:
                        consignee_address.append(addr.text.strip())

        # Fallback to BASICBUYERADDRESS (billing address) if no separate delivery address
        if not consignee_address:
            for addr_list in voucher.findall(".//BASICBUYERADDRESS.LIST"):
                for addr in addr_list.findall("BASICBUYERADDRESS"):
                    if addr.text and not addr.text.lower().startswith(('email:', 'phone:', 'mobile:')):
                        consignee_address.append(addr.text.strip())

        if consignee_address:
            consignee_data["ADDRESS"] = ", ".join(consignee_address)

        # Consignee pincode
        consignee_pincode = (
            voucher.findtext(".//CONSIGNEEPINCODE") or
            voucher.findtext(".//BASICSHIPTOPINCODE") or
            voucher.findtext(".//SHIPTOPINCODE") or
            ""
        ).strip()
        if consignee_pincode:
            consignee_data["PINCODE"] = consignee_pincode

        # Consignee state
        consignee_state = (
            voucher.findtext(".//CONSIGNEESTATENAME") or
            voucher.findtext(".//BASICSHIPTOSTATENAME") or
            voucher.findtext(".//SHIPTOSTATENAME") or
            ""
        ).strip()
        if consignee_state:
            consignee_data["STATE"] = consignee_state

        # Consignee GST number
        consignee_gstin = (
            voucher.findtext(".//CONSIGNEEGSTIN") or
            voucher.findtext(".//BASICSHIPTOGSTIN") or
            voucher.findtext(".//SHIPTOGSTIN") or
            ""
        ).strip()
        if consignee_gstin:
            consignee_data["GSTIN"] = consignee_gstin

        # Consignee place (city)
        consignee_place = (
            voucher.findtext(".//CONSIGNEEPLACE") or
            voucher.findtext(".//SHIPTOPLACE") or
            voucher.findtext(".//BASICSHIPTOPLACE") or
            ""
        ).strip()
        if consignee_place:
            consignee_data["PLACE"] = consignee_place

        if consignee_data:
            data["CONSIGNEE"] = consignee_data

        # Extract dispatch/delivery details for vehicle sync
        # "Dispatched through" field - vehicle number (BASICSHIPPEDBY in TallyPrime)
        dispatched_through = (
            voucher.findtext(".//BASICSHIPPEDBY") or
            voucher.findtext(".//DISPATCHEDTHROUGH") or
            voucher.findtext(".//BASICDISPATCHEDTHROUGH") or
            voucher.findtext(".//DESPATCHEDTHROUGH") or
            ""
        ).strip()
        if dispatched_through:
            data["DISPATCHEDTHROUGH"] = dispatched_through

        # "Motor Vehicle No." field - alternative vehicle number
        motor_vehicle_no = (
            voucher.findtext(".//GOODSVEHICLENUMBER") or
            voucher.findtext(".//MOTORVEHICLENO") or
            voucher.findtext(".//BASICMOTORVEHICLENO") or
            voucher.findtext(".//VATVEHICLENUMBER") or
            voucher.findtext(".//VATVEHICLENO") or
            voucher.findtext(".//VEHICLENO") or
            ""
        ).strip()
        if motor_vehicle_no:
            data["MOTORVEHICLENO"] = motor_vehicle_no

        # "Terms of Delivery" field - determines challan type (BASICORDERTERMS in TallyPrime)
        terms_of_delivery = (
            voucher.findtext(".//BASICORDERTERMS") or
            voucher.findtext(".//TERMSOFDELIVERY") or
            voucher.findtext(".//BASICTERMSOFDELIVERY") or
            voucher.findtext(".//DELIVERYTERMS") or
            ""
        ).strip()
        if terms_of_delivery:
            data["TERMSOFDELIVERY"] = terms_of_delivery

        # "PO Number" / "Reference" field - Purchase Order reference
        po_number = (
            voucher.findtext(".//REFERENCE") or
            voucher.findtext(".//BASICPURCHASEORDERNO") or
            voucher.findtext(".//PURCHASEORDERNO") or
            voucher.findtext(".//BASICORDERREF") or
            voucher.findtext(".//ORDERREF") or
            voucher.findtext(".//VOUCHERREFERENCE") or
            voucher.findtext(".//BASICBUYERORDERNO") or
            ""
        ).strip()
        if po_number:
            data["PONUMBER"] = po_number

        # "Order No(s)" field â€” customer's PO / order number in Tally Prime
        # Tally stores this in SALESORDERDETAILS.LIST â†’ ORDERNO or PARTYORDERNO
        order_no = (
            voucher.findtext(".//PARTYORDERNO") or
            voucher.findtext(".//SALESORDERNO") or
            voucher.findtext(".//ORDERNO") or
            voucher.findtext(".//BASICPURCHASEORDERNO") or
            ""
        ).strip()
        # Also check inside SALESORDERDETAILS.LIST
        if not order_no:
            for sod in voucher.findall(".//SALESORDERDETAILS.LIST"):
                order_no = (sod.findtext("ORDERNO") or sod.findtext("PARTYORDERNO") or "").strip()
                if order_no:
                    break
        if order_no:
            data["PARTYORDERNO"] = order_no

        # "Order Date" field â€” PO date matching the Order No(s)
        order_date = (
            voucher.findtext(".//PARTYORDERDATE") or
            voucher.findtext(".//BASICORDERDATE") or
            voucher.findtext(".//ORDERDATE") or
            voucher.findtext(".//SALESORDERDATE") or
            ""
        ).strip()
        if not order_date:
            for sod in voucher.findall(".//SALESORDERDETAILS.LIST"):
                order_date = (sod.findtext("ORDERDATE") or sod.findtext("PARTYORDERDATE") or "").strip()
                if order_date:
                    break
        if order_date:
            data["PARTYORDERDATE"] = order_date

        # "Other References" field â€” free text reference (e.g. "Delivery")
        # "Order Details -> Other References" field (where KRR puts "D"/"Delivery").
        # EMPIRICALLY (Tally Prime export): this field exports as <BASICORDERREF> - NOT as
        # <OTHERREFERENCE> (that import tag does not round-trip). Read BASICORDERREF here so the
        # mandatory OTHERREFERENCE check in fetch_invoices.py sees the value; otherwise the DC was
        # dropped as "OTHERREFERENCE is empty". The other tags are kept as fallbacks.
        other_ref = (
            voucher.findtext(".//BASICORDERREF") or
            voucher.findtext("OTHERREFERENCE") or
            voucher.findtext(".//OTHERREFERENCE") or
            voucher.findtext(".//VOUCHERREFERENCE") or
            voucher.findtext(".//REFERENCE2") or
            ""
        ).strip()
        if other_ref:
            data["OTHERREFERENCE"] = other_ref

        # Unified vehicle number: prefer DISPATCHEDTHROUGH, fallback to MOTORVEHICLENO
        vehicle_no = data.get("DISPATCHEDTHROUGH") or data.get("MOTORVEHICLENO") or ""
        if vehicle_no:
            data["VEHICLENO"] = vehicle_no

        # "Dispatch Doc No." field — often used to store driver/incharge text in Tally
        dispatch_doc_no = (
            voucher.findtext(".//BASICDOCUMENTNO") or
            voucher.findtext(".//BASICSHIPDOCUMENTNO") or
            voucher.findtext(".//DISPATCHDOCUMENTNO") or
            voucher.findtext(".//DISPATCHDOCNO") or
            ""
        ).strip()

        # Some Customer Pickup DCs store incharge person instead of driver.
        incharge_name = (
            voucher.findtext(".//INCHARGENAME") or
            voucher.findtext(".//INCHARGE") or
            voucher.findtext(".//CONTACTPERSON") or
            voucher.findtext(".//BASICCONTACTPERSON") or
            ""
        ).strip()
        if incharge_name:
            data["INCHARGENAME"] = incharge_name

        # Prefer explicit dispatch/driver field; fallback to incharge for pickup-style entries.
        effective_driver_name = dispatch_doc_no or incharge_name
        if dispatch_doc_no:
            data["DISPATCHDOCNO"] = dispatch_doc_no
        if effective_driver_name:
            data["DRIVERNAME"] = effective_driver_name

        # Extract ledger entries for tax information
        ledger_entries = []
        for ledger_tag in ["LEDGERENTRIES.LIST", "ALLLEDGERENTRIES.LIST"]:
            for ledger in voucher.findall(f".//{ledger_tag}"):
                entry = {}
                for child in ledger:
                    if child.tag.endswith(".LIST"):
                        continue
                    k = child.tag.upper()
                    if k.startswith("TEMP"):
                        continue
                    v = (child.text or "").strip()
                    if v:
                        entry[k] = v
                if entry:
                    ledger_entries.append(entry)
        if ledger_entries:
            data["LEDGERENTRIES"] = ledger_entries

        vouchers.append(data)
    return vouchers


def get_ledger_by_name(company_name: str, ledger_name: str, url: Optional[str] = None) -> Optional[Dict]:
    """Fetch a single ledger by name from Tally with ALL fields including mailing details."""
    # Escape XML special characters in names
    from xml.sax.saxutils import escape as xml_escape
    safe_company = xml_escape(company_name)
    safe_ledger = xml_escape(ledger_name)
    # Use * to get ALL fields including nested lists like LEDGERMAILINGDETAILS.LIST
    xml = f"""
<ENVELOPE>
  <HEADER>
    <VERSION>1</VERSION>
    <TALLYREQUEST>Export</TALLYREQUEST>
    <TYPE>Collection</TYPE>
    <ID>SingleLedger</ID>
  </HEADER>
  <BODY>
    <DESC>
      <STATICVARIABLES>
        <SVCURRENTCOMPANY>{safe_company}</SVCURRENTCOMPANY>
      </STATICVARIABLES>
      <TDL>
        <TDLMESSAGE>
          <COLLECTION ISMODIFY="No" ISFIXED="No" ISINITIALIZE="Yes" ISOPTION="No" ISINTERNAL="No" NAME="SingleLedger">
            <TYPE>Ledger</TYPE>
            <FILTERS>ByName</FILTERS>
            <NATIVEMETHOD>*</NATIVEMETHOD>
          </COLLECTION>
          <SYSTEM TYPE="Formulae" NAME="ByName">$NAME = "{safe_ledger}"</SYSTEM>
        </TDLMESSAGE>
      </TDL>
    </DESC>
  </BODY>
</ENVELOPE>
"""
    try:
        resp = send_request(xml, url)
        ledgers = parse_ledgers_full(resp)
        return ledgers[0] if ledgers else None
    except Exception:
        logger.exception("Failed to fetch ledger %s", ledger_name)
        return None


def parse_ledgers_full(response_xml: str) -> List[Dict]:
    """
    Parse ledger response with ALL fields including nested lists like:
    - LEDGERMAILINGDETAILS.LIST (for multiple mailing/delivery addresses)
    - ADDRESS.LIST (for primary address)
    """
    ledgers = []
    root = ET.fromstring(_clean_invalid_char_refs(response_xml))

    def parse_nested_lists(element):
        """Recursively parse nested .LIST elements, handling multiple elements with same tag."""
        result = {}
        for child in element:
            tag = child.tag.upper()
            if child.tag.endswith(".LIST"):
                list_name = tag.replace(".LIST", "_LIST")
                if list_name not in result:
                    result[list_name] = []
                list_item = parse_nested_lists(child)
                if list_item:
                    result[list_name].append(list_item)
            else:
                text = (child.text or "").strip()
                # Handle multiple elements with same tag (e.g., multiple ADDRESS elements)
                if tag in result:
                    # Convert to list if not already
                    if not isinstance(result[tag], list):
                        result[tag] = [result[tag]]
                    result[tag].append(text)
                else:
                    result[tag] = text
        return result

    def extract_address_lines(element):
        """Extract all ADDRESS elements from an ADDRESS.LIST element."""
        addresses = []
        for addr in element.findall("ADDRESS"):
            if addr.text:
                addresses.append(addr.text.strip())
        return addresses

    def filter_address_parts(address_lines: list) -> tuple:
        """
        Filter address lines to separate actual address from email/phone.
        Returns (address_str, extracted_email, extracted_phone)
        """
        addr_parts = []
        extracted_email = ""
        extracted_phone = ""

        for line in address_lines:
            line_lower = line.lower()
            # Check if this line is email
            if line_lower.startswith("email:") or (("@" in line) and ("." in line.split("@")[-1])):
                email_match = re.search(r'[\w.+-]+@[\w.-]+\.\w+', line)
                if email_match:
                    extracted_email = email_match.group(0)
            # Check if this line is phone
            elif line_lower.startswith("phone:") or line_lower.startswith("ph:") or line_lower.startswith("mobile:") or line_lower.startswith("tel:"):
                phone_match = re.search(r'[\d\s\-+]+', line)
                if phone_match:
                    phone = re.sub(r'[^\d+]', '', phone_match.group(0))
                    if len(phone) >= 10:
                        extracted_phone = phone[:15]
            else:
                # Regular address line
                addr_parts.append(line)

        return (", ".join(addr_parts), extracted_email, extracted_phone)

    # Parse from Collection-based response
    for collection in root.findall(".//COLLECTION"):
        for ledger in collection:
            if ledger.tag == "LEDGER":
                data = {}

                # Extract the NAME attribute from the LEDGER element
                ledger_name = ledger.get("NAME", "")
                if ledger_name:
                    data["NAME"] = ledger_name

                # Parse all children including nested lists
                for child in ledger:
                    tag = child.tag.upper()
                    if child.tag.endswith(".LIST"):
                        list_name = tag.replace(".LIST", "_LIST")
                        if list_name not in data:
                            data[list_name] = []
                        list_item = parse_nested_lists(child)
                        if list_item:
                            data[list_name].append(list_item)
                    else:
                        # Handle special character encoding
                        text = (child.text or "").strip()
                        if text:
                            text = text.replace('&#4;', '').strip()
                        data[tag] = text

                # Extract primary address from LEDMAILINGDETAILS.LIST (primary mailing details)
                # This list contains the main mailing address with potentially embedded email/phone
                for mailing_elem in ledger.findall("LEDMAILINGDETAILS.LIST"):
                    # Get address from nested ADDRESS.LIST
                    for addr_list in mailing_elem.findall("ADDRESS.LIST"):
                        address_lines = extract_address_lines(addr_list)
                        if address_lines:
                            addr_str, extracted_email, extracted_phone = filter_address_parts(address_lines)
                            if addr_str:
                                data["PRIMARY_ADDRESS"] = addr_str
                            if extracted_email and not data.get("EMAIL"):
                                data["EMAIL"] = extracted_email
                            if extracted_phone and not data.get("MOBILE"):
                                data["MOBILE"] = extracted_phone
                            break
                    # Also get pincode, state, country from LEDMAILINGDETAILS.LIST
                    pincode = (mailing_elem.findtext("PINCODE") or "").strip()
                    state = (mailing_elem.findtext("STATE") or mailing_elem.findtext("PRIORSTATENAME") or "").strip()
                    country = (mailing_elem.findtext("COUNTRY") or mailing_elem.findtext("COUNTRYNAME") or "").strip()
                    if pincode and not data.get("PINCODE"):
                        data["PINCODE"] = pincode
                    if state and not data.get("STATE"):
                        data["STATE"] = state
                    if country and not data.get("COUNTRY"):
                        data["COUNTRY"] = country
                    break  # Use first LEDMAILINGDETAILS.LIST as primary

                # Fallback: try direct ADDRESS.LIST at ledger level
                if not data.get("PRIMARY_ADDRESS"):
                    for addr_list in ledger.findall("ADDRESS.LIST"):
                        address_lines = extract_address_lines(addr_list)
                        if address_lines:
                            addr_str, extracted_email, extracted_phone = filter_address_parts(address_lines)
                            if addr_str:
                                data["PRIMARY_ADDRESS"] = addr_str
                            if extracted_email and not data.get("EMAIL"):
                                data["EMAIL"] = extracted_email
                            if extracted_phone and not data.get("MOBILE"):
                                data["MOBILE"] = extracted_phone
                            break

                # Extract delivery addresses from LEDMULTIADDRESSLIST.LIST
                delivery_addresses = []
                for multi_addr_elem in ledger.findall("LEDMULTIADDRESSLIST.LIST"):
                    addr_info = {
                        "name": (multi_addr_elem.findtext("ADDRESSNAME") or multi_addr_elem.findtext("MAILINGNAME") or "").strip(),
                        "address": "",
                        "state": (multi_addr_elem.findtext("STATE") or multi_addr_elem.findtext("PRIORSTATENAME") or "").strip(),
                        "country": (multi_addr_elem.findtext("COUNTRYNAME") or multi_addr_elem.findtext("COUNTRY") or "").strip(),
                        "pincode": (multi_addr_elem.findtext("PINCODE") or "").strip(),
                        "gstin": (multi_addr_elem.findtext("PARTYGSTIN") or "").strip(),
                    }
                    # Get address from nested ADDRESS.LIST
                    for addr_list in multi_addr_elem.findall("ADDRESS.LIST"):
                        address_lines = extract_address_lines(addr_list)
                        if address_lines:
                            # Filter email/phone from delivery addresses too
                            addr_str, _, _ = filter_address_parts(address_lines)
                            if addr_str:
                                addr_info["address"] = addr_str
                            break
                    if addr_info["address"] or addr_info["name"]:
                        delivery_addresses.append(addr_info)
                if delivery_addresses:
                    data["DELIVERY_ADDRESSES"] = delivery_addresses

                # Extract GSTIN from LEDGSTREGDETAILS.LIST if not already set
                if not data.get("GSTIN"):
                    for gst_elem in ledger.findall("LEDGSTREGDETAILS.LIST"):
                        gstin = (gst_elem.findtext("GSTIN") or "").strip()
                        if gstin:
                            data["GSTIN"] = gstin
                            break

                # Extract email and phone
                data["EMAIL"] = data.get("EMAIL", "") or data.get("LEDGEREMAIL", "") or data.get("EMAILID", "")
                data["MOBILE"] = data.get("LEDGERMOBILE", "") or data.get("MOBILE", "") or data.get("PHONENUMBER", "")
                data["PAN"] = data.get("INCOMETAXNUMBER", "") or data.get("PANNUMBER", "")
                data["GSTIN"] = data.get("GSTIN", "") or data.get("PARTYGSTIN", "") or data.get("GSTREGISTRATION", "")
                data["STATE"] = data.get("PRIORSTATENAME", "") or data.get("STATENAME", "") or data.get("LEDSTATENAME", "")
                data["COUNTRY"] = data.get("COUNTRYNAME", "") or data.get("COUNTRYOFRESIDENCE", "")
                data["PINCODE"] = data.get("PINCODE", "") or data.get("LEDGERPINCODE", "")

                ledgers.append(data)

    # Fallback: try direct LEDGER search if no ledgers found
    if not ledgers:
        for ledger in root.findall(".//LEDGER"):
            data = {}
            ledger_name = ledger.get("NAME", "")
            if ledger_name:
                data["NAME"] = ledger_name

            for child in ledger:
                tag = child.tag.upper()
                if child.tag.endswith(".LIST"):
                    list_name = tag.replace(".LIST", "_LIST")
                    if list_name not in data:
                        data[list_name] = []
                    list_item = parse_nested_lists(child)
                    if list_item:
                        data[list_name].append(list_item)
                else:
                    text = (child.text or "").strip()
                    if text:
                        text = text.replace('&#4;', '').strip()
                    data[tag] = text

            # Extract primary address from LEDMAILINGDETAILS.LIST (primary mailing details)
            for mailing_elem in ledger.findall("LEDMAILINGDETAILS.LIST"):
                for addr_list in mailing_elem.findall("ADDRESS.LIST"):
                    address_lines = extract_address_lines(addr_list)
                    if address_lines:
                        addr_str, extracted_email, extracted_phone = filter_address_parts(address_lines)
                        if addr_str:
                            data["PRIMARY_ADDRESS"] = addr_str
                        if extracted_email and not data.get("EMAIL"):
                            data["EMAIL"] = extracted_email
                        if extracted_phone and not data.get("MOBILE"):
                            data["MOBILE"] = extracted_phone
                        break
                # Get pincode, state, country from LEDMAILINGDETAILS.LIST
                pincode = (mailing_elem.findtext("PINCODE") or "").strip()
                state = (mailing_elem.findtext("STATE") or mailing_elem.findtext("PRIORSTATENAME") or "").strip()
                country = (mailing_elem.findtext("COUNTRY") or mailing_elem.findtext("COUNTRYNAME") or "").strip()
                if pincode and not data.get("PINCODE"):
                    data["PINCODE"] = pincode
                if state and not data.get("STATE"):
                    data["STATE"] = state
                if country and not data.get("COUNTRY"):
                    data["COUNTRY"] = country
                break  # Use first LEDMAILINGDETAILS.LIST as primary

            # Fallback: try direct ADDRESS.LIST at ledger level
            if not data.get("PRIMARY_ADDRESS"):
                for addr_list in ledger.findall("ADDRESS.LIST"):
                    address_lines = extract_address_lines(addr_list)
                    if address_lines:
                        addr_str, extracted_email, extracted_phone = filter_address_parts(address_lines)
                        if addr_str:
                            data["PRIMARY_ADDRESS"] = addr_str
                        if extracted_email and not data.get("EMAIL"):
                            data["EMAIL"] = extracted_email
                        if extracted_phone and not data.get("MOBILE"):
                            data["MOBILE"] = extracted_phone
                        break

            # Extract delivery addresses from LEDMULTIADDRESSLIST.LIST
            delivery_addresses = []
            for multi_addr_elem in ledger.findall("LEDMULTIADDRESSLIST.LIST"):
                addr_info = {
                    "name": (multi_addr_elem.findtext("ADDRESSNAME") or multi_addr_elem.findtext("MAILINGNAME") or "").strip(),
                    "address": "",
                    "state": (multi_addr_elem.findtext("STATE") or multi_addr_elem.findtext("PRIORSTATENAME") or "").strip(),
                    "country": (multi_addr_elem.findtext("COUNTRYNAME") or multi_addr_elem.findtext("COUNTRY") or "").strip(),
                    "pincode": (multi_addr_elem.findtext("PINCODE") or "").strip(),
                    "gstin": (multi_addr_elem.findtext("PARTYGSTIN") or "").strip(),
                }
                for addr_list in multi_addr_elem.findall("ADDRESS.LIST"):
                    address_lines = extract_address_lines(addr_list)
                    if address_lines:
                        addr_str, _, _ = filter_address_parts(address_lines)
                        if addr_str:
                            addr_info["address"] = addr_str
                        break
                if addr_info["address"] or addr_info["name"]:
                    delivery_addresses.append(addr_info)
            if delivery_addresses:
                data["DELIVERY_ADDRESSES"] = delivery_addresses

            # Extract GSTIN from LEDGSTREGDETAILS.LIST if not already set
            if not data.get("GSTIN"):
                for gst_elem in ledger.findall("LEDGSTREGDETAILS.LIST"):
                    gstin = (gst_elem.findtext("GSTIN") or "").strip()
                    if gstin:
                        data["GSTIN"] = gstin
                        break

            data["EMAIL"] = data.get("EMAIL", "") or data.get("LEDGEREMAIL", "") or data.get("EMAILID", "")
            data["MOBILE"] = data.get("LEDGERMOBILE", "") or data.get("MOBILE", "") or data.get("PHONENUMBER", "")
            data["PAN"] = data.get("INCOMETAXNUMBER", "") or data.get("PANNUMBER", "")
            data["GSTIN"] = data.get("GSTIN", "") or data.get("PARTYGSTIN", "") or data.get("GSTREGISTRATION", "")
            data["STATE"] = data.get("PRIORSTATENAME", "") or data.get("STATENAME", "") or data.get("LEDSTATENAME", "")
            data["COUNTRY"] = data.get("COUNTRYNAME", "") or data.get("COUNTRYOFRESIDENCE", "")
            data["PINCODE"] = data.get("PINCODE", "") or data.get("LEDGERPINCODE", "")

            ledgers.append(data)

    return ledgers


def get_stock_item_by_name(company_name: str, item_name: str, url: Optional[str] = None) -> Optional[Dict]:
    """Fetch a single stock item by name from Tally with all details including HSN and GST."""
    # Use * to get ALL fields including nested lists like HSNDETAILS.LIST and GSTDETAILS.LIST
    xml = f"""
<ENVELOPE>
  <HEADER>
    <VERSION>1</VERSION>
    <TALLYREQUEST>Export</TALLYREQUEST>
    <TYPE>Collection</TYPE>
    <ID>SingleStockItem</ID>
  </HEADER>
  <BODY>
    <DESC>
      <STATICVARIABLES>
        <SVCURRENTCOMPANY>{company_name}</SVCURRENTCOMPANY>
      </STATICVARIABLES>
      <TDL>
        <TDLMESSAGE>
          <COLLECTION ISMODIFY="No" NAME="SingleStockItem">
            <TYPE>StockItem</TYPE>
            <FILTERS>ByName</FILTERS>
            <NATIVEMETHOD>*</NATIVEMETHOD>
          </COLLECTION>
          <SYSTEM TYPE="Formulae" NAME="ByName">$NAME = "{item_name}"</SYSTEM>
        </TDLMESSAGE>
      </TDL>
    </DESC>
  </BODY>
</ENVELOPE>
"""
    try:
        resp = send_request(xml, url)
        items = parse_stock_items_full(resp)
        return items[0] if items else None
    except Exception:
        logger.exception("Failed to fetch stock item %s", item_name)
        return None


# Opt-in Day Book coalescing cache. When active (between begin/end_day_book_cache()),
# identical Day Book exports — same (company, url, from, to) — are fetched from Tally ONCE
# and reused. The automation cycle turns this on so the DC fetch and the sales-invoice fetch
# (which issue the identical Day Book request) share a single Tally export instead of two.
# OUTSIDE the cache window (manual refetch, CLI) it is disabled → every call is fresh.
_DAY_BOOK_CACHE: Dict[tuple, List[Dict[str, Any]]] = {}
_day_book_cache_active = False


def begin_day_book_cache() -> None:
    """Start coalescing identical Day Book exports until end_day_book_cache()."""
    global _day_book_cache_active
    _day_book_cache_active = True
    _DAY_BOOK_CACHE.clear()


def end_day_book_cache() -> None:
    """Stop coalescing and drop the cached export (next call fetches fresh)."""
    global _day_book_cache_active
    _day_book_cache_active = False
    _DAY_BOOK_CACHE.clear()


def _fetch_day_book_vouchers(company_name: str, url: Optional[str], from_date: str, to_date: str) -> List[Dict[str, Any]]:
    """Export the Tally Day Book (all vouchers for the date window) and parse to voucher dicts.

    Shared by get_delivery_notes and get_sales_invoices — the request is identical; only the
    voucher-type filter each caller applies afterwards differs. Matches CO_middleware.
    NOTE: the Day Book HIDES post-dated vouchers (voucher date > Tally working date); keep the
    Tally working date current in production.

    When the coalescing cache is active (see begin_day_book_cache), an identical export is
    fetched from Tally once per (company, url, from, to) and reused.
    """
    cache_key = (company_name, url, from_date, to_date)
    if _day_book_cache_active and cache_key in _DAY_BOOK_CACHE:
        logger.info(
            "[DAY BOOK] Reusing cached export %s..%s for '%s' (shared DC + invoice fetch)",
            from_date, to_date, company_name,
        )
        return _DAY_BOOK_CACHE[cache_key]
    daybook_xml = f"""
<ENVELOPE>
  <HEADER>
    <VERSION>1</VERSION>
    <TALLYREQUEST>Export</TALLYREQUEST>
    <TYPE>Data</TYPE>
    <ID>Day Book</ID>
  </HEADER>
  <BODY>
    <DESC>
      <STATICVARIABLES>
        <SVCURRENTCOMPANY>{company_name}</SVCURRENTCOMPANY>
        <SVFROMDATE>{from_date}</SVFROMDATE>
        <SVTODATE>{to_date}</SVTODATE>
        <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
      </STATICVARIABLES>
    </DESC>
  </BODY>
</ENVELOPE>
"""
    resp = send_request(daybook_xml, url, timeout=180)
    vouchers = parse_delivery_notes(resp)
    if _day_book_cache_active:
        _DAY_BOOK_CACHE[cache_key] = vouchers
    return vouchers


def get_delivery_notes(company_name: str, url: Optional[str] = None, from_date: str = "20240101", to_date: str = "20991231"):
    """
    Fetch Delivery Notes from Tally using Day Book report.

    Uses Tally's Day Book XML export which returns all vouchers for a date range.
    Filters delivery-type vouchers on the Python side (excludes vouchers, only gets daybook entries).
    
    Args:
        company_name: Tally company name
        url: Tally server URL
        from_date: Start date (YYYYMMDD format)
        to_date: End date (YYYYMMDD format)
    
    Returns:
        List of delivery note vouchers from daybook only
    """
    # Use the caller's date range as-is (controlled by DC_PAST_DAYS / DC_FUTURE_DAYS in .env)
    original_from_date = from_date
    original_to_date = to_date

    logger.info("=" * 80)
    logger.info("DAY BOOK FETCH STARTED")
    logger.info("=" * 80)
    logger.info("Company: %s", company_name)
    logger.info(
        "Date Range: %s to %s",
        from_date,
        to_date,
    )
    logger.info("=" * 80)

    try:
        # Delivery-parented voucher types — authoritative list from the voucher-type
        # master (PARENT == "Delivery Note"). This catches custom/MISSPELLED names like
        # "DELEVERY NOTE - BT" / "DELEVERY NOTE - VALLAM" that keyword matching misses,
        # mirroring how get_sales_invoices resolves Sales-parented types.
        delivery_types: List[str] = []
        try:
            delivery_types = get_delivery_voucher_types_cached(company_name, url)
            if delivery_types:
                logger.info(
                    "Detected %d active Delivery voucher types for company '%s': %s",
                    len(delivery_types), company_name, ", ".join(delivery_types)
                )
        except Exception as exc:
            logger.warning("Could not fetch dynamic Delivery voucher types for '%s': %s", company_name, exc)
        delivery_types_lower = {t.strip().lower() for t in (delivery_types or [])}

        # Fallback keyword match for custom/misspelled naming when the master lookup is
        # unavailable. Covers the del[ie]v[ae]ry spelling family (delivery/delivary/
        # delevery/delevary), plus challan/DC.
        delivery_keywords = ("delivery", "delivary", "delevery", "delevary", "challan")

        def _is_delivery(v):
            vtype = (v.get("VOUCHERTYPENAME") or v.get("VOUCHERTYPE") or "").strip().lower()
            if delivery_types_lower and vtype in delivery_types_lower:
                return True
            # Match whole-word "dc" to avoid accidental matches in unrelated text.
            return any(kw in vtype for kw in delivery_keywords) or bool(re.search(r"\bdc\b", vtype))

        logger.info("[FUNCTION] Sending Day Book request to Tally...")
        print("[FUNCTION] Sending Day Book request to Tally...")
        all_vouchers = _fetch_day_book_vouchers(company_name, url, from_date, to_date)
        logger.info("[FUNCTION] Parsed %d total vouchers from Day Book", len(all_vouchers))
        print(f"[FUNCTION] Parsed {len(all_vouchers)} total vouchers from Day Book")

        # Log all voucher types found for debugging
        vtypes_found = set()
        for v in all_vouchers:
            vt = (v.get("VOUCHERTYPENAME") or v.get("VOUCHERTYPE") or "UNKNOWN").strip()
            vtypes_found.add(vt)
        if vtypes_found:
            logger.info("[FUNCTION] Voucher types found in Day Book: %s", ", ".join(sorted(vtypes_found)))
            print(f"[FUNCTION] Voucher types found in Day Book: {', '.join(sorted(vtypes_found))}")

        logger.info("[FUNCTION] Filtering for delivery vouchers only (excluding vouchers)...")
        print("[FUNCTION] Filtering for delivery vouchers only (excluding vouchers)...")
        delivery_vouchers = [v for v in all_vouchers if _is_delivery(v)]

        # Strict date-window filter: only keep DCs in yesterday/today/tomorrow.
        # Tally Day Book may occasionally return vouchers outside requested dates.
        def _voucher_in_allowed_window(voucher: Dict[str, Any]) -> bool:
            raw_date = str(voucher.get("DATE") or "").strip()
            digits = "".join(ch for ch in raw_date if ch.isdigit())
            if len(digits) != 8:
                logger.debug(
                    "[FUNCTION] Skipping voucher with non-YYYYMMDD DATE='%s' (dc_no=%s)",
                    raw_date,
                    voucher.get("VOUCHERNUMBER", "?"),
                )
                return False
            return from_date <= digits <= to_date

        pre_date_count = len(delivery_vouchers)
        delivery_vouchers = [v for v in delivery_vouchers if _voucher_in_allowed_window(v)]
        dropped_count = pre_date_count - len(delivery_vouchers)
        if dropped_count > 0:
            logger.warning(
                "[FUNCTION] Dropped %d delivery vouchers outside date window %s..%s",
                dropped_count,
                from_date,
                to_date,
            )

        logger.info(
            "[FUNCTION] Day Book Summary: Date Range %s to %s — %d total vouchers, %d delivery notes (daybook only) for company '%s'",
            from_date, to_date, len(all_vouchers), len(delivery_vouchers), company_name,
        )
        print(f"[FUNCTION] Day Book Summary: {len(all_vouchers)} total vouchers, {len(delivery_vouchers)} delivery notes (daybook only)")

        # Log each DC found with detailed info
        logger.info("[FUNCTION] Delivery Notes Found:")
        print("[FUNCTION] Delivery Notes Found:")
        for i, v in enumerate(delivery_vouchers, 1):
            dc_no = v.get("VOUCHERNUMBER", "?")
            dc_date = v.get("DATE", "?")
            party = v.get("PARTYLEDGERNAME", "?")
            items_count = len(v.get("INVENTORY", []))
            vtype = v.get("VOUCHERTYPENAME", v.get("VOUCHERTYPE", "?"))
            
            log_msg = f"  DC #{i}: No={dc_no} | Date={dc_date} | Party={party} | Type={vtype} | Items={items_count}"
            logger.info("[FUNCTION] %s", log_msg)
            print(f"[FUNCTION] {log_msg}")

        logger.info("=" * 80)
        logger.info("DAY BOOK FETCH COMPLETED SUCCESSFULLY")
        logger.info("=" * 80)
        print("=" * 80)
        print("DAY BOOK FETCH COMPLETED SUCCESSFULLY")
        print("=" * 80)

        return delivery_vouchers

    except Exception as e:
        logger.error("[FUNCTION] Day Book fetch failed for company '%s': %s", company_name, e, exc_info=True)
        print(f"[FUNCTION] ERROR: Day Book fetch failed: {e}")
        logger.info("=" * 80)
        logger.info("DAY BOOK FETCH FAILED")
        logger.info("=" * 80)
        return []


def get_sales_invoices(company_name: str, url: Optional[str] = None, from_date: str = "20240101", to_date: str = "20991231"):
    """
    Fetch Sales Invoices from Tally using the Day Book report (same source as the DC fetch).

    Strategy: one Day Book export (TYPE=Data / ID=Day Book) returns all vouchers for the date
    window; we then keep only Sales-parented voucher types (dynamic list via
    get_sales_voucher_types, plus an "invoice"/"sales" keyword fallback for custom naming).
    NOTE: the Day Book HIDES post-dated vouchers (voucher date > Tally working date).
    """
    # Sales-parented voucher types — used to filter the Day Book result down to invoices.
    sales_types: List[str] = []
    try:
        sales_types = get_sales_voucher_types(company_name, url)
        if sales_types:
            logger.info(
                "Detected %d active Sales voucher types for company '%s': %s",
                len(sales_types), company_name, ", ".join(sales_types)
            )
    except Exception as exc:
        logger.warning("Could not fetch dynamic Sales voucher types for '%s': %s", company_name, exc)
    sales_types_lower = {t.strip().lower() for t in (sales_types or [])}

    def _is_sales(v) -> bool:
        vtype = (v.get("VOUCHERTYPENAME") or v.get("VOUCHERTYPE") or "").strip().lower()
        if sales_types_lower and vtype in sales_types_lower:
            return True
        # Fallback keyword match for custom/edge naming.
        return ("invoice" in vtype) or ("sales" in vtype)

    def _in_window(v) -> bool:
        digits = "".join(ch for ch in str(v.get("DATE") or "") if ch.isdigit())
        return len(digits) == 8 and from_date <= digits <= to_date

    # Single Day Book export (same source as the DC fetch), then filter to Sales vouchers.
    try:
        all_vouchers = _fetch_day_book_vouchers(company_name, url, from_date, to_date)
    except Exception as exc:
        logger.error("Day Book fetch failed for sales invoices (company '%s'): %s",
                     company_name, exc, exc_info=True)
        return []

    invoices = [v for v in all_vouchers if _is_sales(v) and _in_window(v)]
    logger.info(
        "Returning %d sales invoices (Day Book) for company '%s' between %s and %s",
        len(invoices), company_name, from_date, to_date,
    )
    return invoices


# ============================================================================
# TallyClient Class Wrapper for Arasan Gas Middleware
# ============================================================================

class TallyClient:
    """
    Class wrapper around Tally API functions for compatibility with middleware.
    Maps customer/product terminology to Tally's ledger/stock_item terminology.
    """
    
    def __init__(self, url: str = "http://localhost:9000/"):
        self.url = url.rstrip("/") + "/"
    
    def get_customers(self, company_name: str) -> List[Dict]:
        """
        Fetch customers (Sundry Debtors + all sub-groups) from Tally company.
        Uses CHILDOF + BELONGSTO to fetch only Sundry Debtors at Tally XML level.

        Args:
            company_name: Tally company name

        Returns:
            List of customer dictionaries with normalized fields
        """
        ledgers = get_sundry_debtors(company_name, self.url)

        customers = []
        for ledger in ledgers:
            customer = {
                'guid': ledger.get("GUID", ""),
                'name': ledger.get("NAME", ""),
                'parent_group': ledger.get("PARENT", ""),
                'gstin': ledger.get("GSTIN", "") or ledger.get("PARTYGSTIN", "") or ledger.get("GSTREGISTRATION", ""),
                'pan': ledger.get("INCOMETAXNUMBER", "") or ledger.get("PANNUMBER", ""),
                'address': ", ".join(ledger.get("ADDRESSES", [])) if ledger.get("ADDRESSES") else "",
                'state': ledger.get("STATENAME", "") or ledger.get("PRIORSTATENAME", ""),
                'city': "",
                'pincode': ledger.get("PINCODE", ""),
                'phone': ledger.get("MOBILE", "") or ledger.get("LEDGERMOBILE", ""),
                'email': ledger.get("EMAIL", "") or ledger.get("LEDGEREMAIL", "")
            }
            customers.append(customer)

        return customers
    
    def get_products(self, company_name: str) -> List[Dict]:
        """
        Fetch products (stock items) from Tally company.
        Includes HSN code and GST rates.

        Args:
            company_name: Tally company name

        Returns:
            List of product dictionaries with normalized fields
        """
        # Fetch stock items (uses parse_stock_items_full for HSN/GST)
        stock_items = get_stock_items(company_name, self.url)

        # Normalize field names
        products = []
        for item in stock_items:
            product = {
                'guid': item.get("GUID", ""),
                'name': item.get("NAME", ""),
                'hsn_code': item.get("HSNCODE", ""),
                'unit': item.get("BASEUNITS", ""),
                'rate': self._parse_rate(item.get("STANDARDPRICE", "0")),
                'gst_applicable': item.get("GSTAPPLICABLE", ""),
                'gst_rate': item.get("GST_RATE", 0.0),
                'igst_rate': item.get("IGST_RATE", 0.0),
                'cgst_rate': item.get("CGST_RATE", 0.0),
                'sgst_rate': item.get("SGST_RATE", 0.0),
                'description': item.get("PARENT", "")  # Use parent as description
            }
            products.append(product)

        return products
    
    def _parse_rate(self, rate_str: str) -> float:
        """Parse rate string to float.
        Handles Tally formats: "500.00", "-1000.00", "500.00/Cyl", "1,000.00/Nos"
        """
        try:
            rate_str = str(rate_str).replace(",", "").strip()
            # Tally RATE field is "amount/unit", e.g. "500.00/Cyl" â€” take only the numeric part
            if "/" in rate_str:
                rate_str = rate_str.split("/")[0].strip()
            # Tally AMOUNT fields can have a trailing unit separated by space
            rate_str = rate_str.split()[0] if rate_str else rate_str
            return float(rate_str)
        except (ValueError, TypeError, IndexError):
            return 0.0

    # get_sales_invoices delegates to the module-level function of the same name
    # which accepts (company_name, url, from_date, to_date).
    def get_sales_invoices(self, company_name: str, from_date: str = "20240101", to_date: str = "20991231") -> List[Dict]:
        """
        Fetch sales invoices from Tally company.
        
        Args:
            company_name: Tally company name
            from_date: Start date in YYYYMMDD format
            to_date: End date in YYYYMMDD format
            
        Returns:
            List of invoice dictionaries
        """
        # Call the module-level function
        vouchers = get_sales_invoices(company_name, self.url, from_date, to_date)
        
        # Normalize invoice data for middleware
        invoices = []
        for voucher in vouchers:
            invoice = {
                'guid': voucher.get("GUID", ""),
                'voucher_no': voucher.get("VOUCHERNUMBER", "") or voucher.get("VOUCHERNO", "") or voucher.get("VCHNUMBER", "") or voucher.get("VCHNO", "") or voucher.get("NUMBER", ""),
                'voucher_date': voucher.get("DATE", "") or voucher.get("VOUCHERDATE", "") or voucher.get("DSPVCHDATE", ""),
                'customer_name': voucher.get("PARTYLEDGERNAME", "") or voucher.get("PARTYNAME", ""),
                'customer_guid': "",  # Not in voucher data
                'billing_address': ", ".join(voucher.get("ADDRESSES", [])) if voucher.get("ADDRESSES") else "",
                'delivery_address': voucher.get("CONSIGNEE", {}).get("ADDRESS", "") if voucher.get("CONSIGNEE") else "",
                'total_amount': 0.0,  # Calculate from ledger entries
                'tax_amount': 0.0,   # Calculate from ledger entries
                'items': [],
                # Preserve full voucher so fetch layer can store complete payload for sync
                'raw_voucher': dict(voucher)
            }
            
            # Process inventory items
            for inv_item in voucher.get("INVENTORY", []):
                item = {
                    'item_name': inv_item.get("STOCKITEMNAME", ""),
                    'quantity': self._parse_quantity(inv_item.get("ACTUALQTY", "0")),
                    'rate': self._parse_rate(inv_item.get("RATE", "0")),
                    'amount': self._parse_rate(inv_item.get("AMOUNT", "0"))
                }
                invoice['items'].append(item)
            
            # Calculate totals from ledger entries
            for ledger_entry in voucher.get("LEDGERENTRIES", []):
                amount_str = ledger_entry.get("AMOUNT", "0")
                amount = self._parse_rate(amount_str)

                ledger_name = ledger_entry.get("LEDGERNAME", "").upper()
                if any(tax in ledger_name for tax in ["CGST", "SGST", "IGST", "GST"]):
                    invoice['tax_amount'] += abs(amount)
                elif amount != 0:  # Non-zero non-tax entry â€” party debit (positive) or sales credit (negative)
                    candidate = abs(amount)
                    if candidate > invoice['total_amount']:
                        invoice['total_amount'] = candidate

            # Fallback: LEDGERENTRIES may be empty or all-tax; sum inventory item amounts
            if invoice['total_amount'] == 0.0 and invoice['items']:
                invoice['total_amount'] = sum(abs(item['amount']) for item in invoice['items'])

            invoices.append(invoice)
        
        return invoices
    
    def _parse_quantity(self, qty_str: str) -> float:
        """Parse quantity string to float"""
        try:
            # Remove units and commas
            qty_str = str(qty_str).split()[0].replace(",", "").strip()
            return float(qty_str)
        except (ValueError, TypeError, IndexError):
            return 0.0
