"""
Fetch Sales Invoices (full details, with voucher type) from all active Tally
companies and save them to the local SQLite DB (invoices + invoice_items tables).

Scope: fetch + persist to SQLite only (no CATalytics sync). Voucher types are all
active Sales-parented types, detected dynamically by tally_client.get_sales_invoices.
"""
import json
import logging
import os
from pathlib import Path
from datetime import datetime

import sys
ROOT_DIR = os.path.abspath(os.path.dirname(__file__))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from config import config, BASE_DIR
from logging_utils import DatedDailyFileHandler
import db
import tally_api
from sync_catalytics import create_auto_ticket, _resolve_ref_term


# Order Details -> Other References fields, in priority order. A voucher is a
# "Delivery" voucher only if one of these resolves to "delivery" (e.g. "D"/"Delivery").
_INVOICE_REF_FIELDS = (
    "OTHERREFERENCE", "REFERENCE", "BASICORDERREF",
    "PONUMBER", "VOUCHERREFERENCE", "PARTYORDERNO",
)


# Strict Other-Reference rule (EXACT match) — keep in sync with
# fetch_invoices._FETCHABLE_REF_EXACT.
_FETCHABLE_REF_EXACT = {
    'delivery', 'delivary', 'delevery', 'delevary', 'd',
    'c', 'customer', 'customer pickup',
}


def _is_delivery_voucher(voucher: dict) -> bool:
    """True iff a reference field EXACTLY equals a fetchable keyword — delivery family or
    customer pickup — with NO extra words. Keep in sync with
    fetch_invoices._FETCHABLE_REF_EXACT."""
    for field in _INVOICE_REF_FIELDS:
        val = ' '.join((voucher.get(field) or "").split()).lower()
        if val in _FETCHABLE_REF_EXACT:
            return True
    return False

logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s] [%(levelname)s] %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)
logger = logging.getLogger("tally_sales_invoice_fetcher")


def _attach_invoice_fetch_file_handler():
    """Log sales-invoice fetch operations to a dedicated file."""
    log_path = Path(str(BASE_DIR)) / 'logs' / 'invoice_fetch.log'
    log_path.parent.mkdir(parents=True, exist_ok=True)
    for handler in logger.handlers:
        if getattr(handler, 'name', '') == 'invoice_fetch_file':
            return
    fh = DatedDailyFileHandler(log_path, encoding='utf-8')
    fh.name = 'invoice_fetch_file'
    fh.setLevel(logging.INFO)
    fh.setFormatter(logging.Formatter('[%(asctime)s] [%(levelname)s] %(message)s', '%Y-%m-%d %H:%M:%S'))
    logger.addHandler(fh)


def _attach_invoice_fetch_error_handler():
    """Log sales-invoice fetch errors to a dedicated file."""
    log_path = Path(str(BASE_DIR)) / 'logs' / 'invoice_fetch_errors.log'
    log_path.parent.mkdir(parents=True, exist_ok=True)
    for handler in logger.handlers:
        if getattr(handler, 'name', '') == 'invoice_fetch_error_file':
            return
    fh = DatedDailyFileHandler(log_path, encoding='utf-8')
    fh.name = 'invoice_fetch_error_file'
    fh.setLevel(logging.ERROR)
    fh.setFormatter(logging.Formatter('[%(asctime)s] [%(levelname)s] %(message)s', '%Y-%m-%d %H:%M:%S'))
    logger.addHandler(fh)


_attach_invoice_fetch_file_handler()
_attach_invoice_fetch_error_handler()


def _ensure_invoice_log_files():
    for name in ('invoice_fetch.log', 'invoice_fetch_errors.log'):
        try:
            log_path = Path(str(BASE_DIR)) / 'logs' / name
            log_path.parent.mkdir(parents=True, exist_ok=True)
            if not log_path.exists():
                log_path.touch()
        except Exception:
            pass


_ensure_invoice_log_files()


def _num(value) -> float:
    """Parse a Tally amount/qty string to float, 0.0 on failure."""
    parsed = db._safe_float(value)
    return parsed if parsed is not None else 0.0


def _compute_totals(voucher: dict):
    """
    Compute (total_amount, tax_amount) from a raw sales voucher, mirroring the
    logic in tally_client.TallyClient.get_sales_invoices:
      - tax  = sum of abs(amount) for GST/CGST/SGST/IGST ledger entries
      - total = largest abs(amount) among non-tax, non-zero ledger entries,
                falling back to the sum of inventory line amounts.
    """
    tax = 0.0
    total = 0.0
    entries = voucher.get("LEDGERENTRIES") or voucher.get("ALLLEDGERENTRIES") or []
    for entry in entries:
        amount = _num(entry.get("AMOUNT"))
        ledger_name = (entry.get("LEDGERNAME") or "").upper()
        if any(tax_kw in ledger_name for tax_kw in ("CGST", "SGST", "IGST", "GST")):
            tax += abs(amount)
        elif amount != 0:
            total = max(total, abs(amount))

    if total == 0.0:
        total = sum(abs(_num(item.get("AMOUNT"))) for item in (voucher.get("INVENTORY") or []))

    return round(total, 2), round(tax, 2)


def _map_voucher_to_invoice(voucher: dict, company_name: str) -> dict:
    """Map a raw Tally sales voucher (UPPERCASE keys) to an invoice data dict."""
    invoice_no = (voucher.get("VOUCHERNUMBER") or voucher.get("VOUCHERNO")
                  or voucher.get("VCHNO") or voucher.get("NUMBER") or "").strip()
    # Default to a non-empty type so the UNIQUE(company_id, voucher_type_name, invoice_no)
    # key behaves (SQLite treats NULLs as distinct, which would allow duplicates).
    voucher_type_name = (voucher.get("VOUCHERTYPENAME") or voucher.get("VOUCHERTYPE") or "").strip() or "Sales"
    voucher_date = (voucher.get("DATE") or voucher.get("VOUCHERDATE") or voucher.get("DSPVCHDATE") or "").strip()
    party = (voucher.get("PARTYLEDGERNAME") or voucher.get("PARTYNAME") or "").strip()
    guid = (voucher.get("GUID") or voucher.get("MASTERID") or voucher.get("REMOTEID") or "").strip()
    reference = (voucher.get("REFERENCE") or voucher.get("PONUMBER") or voucher.get("PARTYORDERNO") or "").strip()

    total_amount, tax_amount = _compute_totals(voucher)

    # Nos-quantity rule: the business quantity is the cylinder count (Nos). Tally exports
    # compound qty like "2 CUM =  14.000 Nos". For each CYLINDER/PALLET line, extract Nos;
    # if ANY lacks Nos, mark the invoice invalid (caller skips it). LIQUID products are EXEMPT
    # (sold by volume) and counted as 1 unit. Normalize each line's qty accordingly.
    items = voucher.get("INVENTORY") or []
    items_valid = bool(items)
    pending = []  # (item, nos_text) applied only if the whole invoice is valid
    for it in items:
        sname = (it.get("STOCKITEMNAME") or it.get("ITEMNAME") or "").strip()
        if 'liquid' in sname.lower():
            pending.append((it, "1 Nos"))  # liquid: 1 unit, exempt from Nos requirement
            continue
        raw_qty = it.get("ORIGINAL_BILLEDQTY") or it.get("BILLEDQTY") or it.get("ACTUALQTY") or ""
        nos = tally_api.extract_nos_quantity(raw_qty, it.get("DESCRIPTION"))
        if nos is None:
            items_valid = False
            break
        pending.append((it, f"{nos:g} Nos"))
    if items_valid:
        for it, qty_text in pending:
            it["BILLEDQTY"] = qty_text
            it["ACTUALQTY"] = qty_text

    return {
        'invoice_no': invoice_no,
        'voucher_type_name': voucher_type_name,
        'voucher_date': voucher_date,
        'party_ledger_name': party,
        'tally_guid': guid,
        'reference': reference,
        'total_amount': total_amount,
        'tax_amount': tax_amount,
        'items': items,
        'items_valid': items_valid,
        'data': voucher,
    }


def fetch_sales_invoices_from_all_companies(from_date: str = None, to_date: str = None):
    """
    Fetch sales invoices (all Sales-parented voucher types) from all active Tally
    companies and upsert them into the invoices / invoice_items tables.
    """
    # Invoices are vouchers and live alongside delivery_notes in the tally DB
    # (TALLY_DB_PATH), which is the same file the dashboard reads from. In the
    # single-file KRR deploy this is the same krr_air_gas.sqlite as the master DB.
    conn = db.connect(config.TALLY_DB_PATH)
    db.init_db(conn)

    active_companies = config.get_active_companies()
    stats = {'total_fetched': 0, 'new_saved': 0, 'updated': 0, 'skipped': 0, 'errors': 0}

    if not active_companies:
        logger.error("No active Tally companies configured")
        conn.close()
        return stats

    # Use the SAME Day Book window as the DC fetch so the two fetches issue an identical
    # Day Book export and can share a single Tally call. Mirror fetch_invoices.run_once:
    # TALLY_FROM_DATE/TALLY_TO_DATE override, else _default_date_range(TALLY_DAYS_BACK)
    # which honours DC_PAST_DAYS / DC_FUTURE_DAYS.
    if from_date and to_date:
        fd, td = from_date, to_date
    else:
        from fetch_invoices import _default_date_range
        _from, _to = os.getenv("TALLY_FROM_DATE"), os.getenv("TALLY_TO_DATE")
        if _from and _to:
            fd, td = _from, _to
        else:
            _days_back = os.getenv("TALLY_DAYS_BACK")
            fd, td = _default_date_range(int(_days_back) if _days_back and _days_back.isdigit() else None)

    logger.info(f"Starting sales-invoice fetch from {len(active_companies)} companies")
    logger.info(f"Active companies: {', '.join(active_companies)}")
    logger.info(f"Date range: {fd} to {td}")

    for company_name in active_companies:
        logger.info(f"\n{'='*60}")
        logger.info(f"Processing: {company_name}")
        logger.info(f"{'='*60}")

        try:
            company_id = db.ensure_company(
                conn,
                name=company_name,
                tally_name=company_name,
                entity_id=config.ENTITY_ID,
                tally_url=config.TALLY_URL,
            )

            vouchers = tally_api.get_sales_invoices(company_name, config.TALLY_URL, fd, td)
            stats['total_fetched'] += len(vouchers)

            if not vouchers:
                logger.warning(f"No sales invoices fetched from {company_name}")
                continue

            logger.info(f"Fetched {len(vouchers)} sales invoices from Tally")

            for voucher in vouchers:
                try:
                    data = _map_voucher_to_invoice(voucher, company_name)

                    if not data['invoice_no']:
                        logger.warning(
                            f"[SKIPPED] Invoice with empty number "
                            f"(type: {data['voucher_type_name']}, party: {data['party_ledger_name'] or 'N/A'})"
                        )
                        stats['skipped'] += 1
                        continue

                    # Fetch only Delivery vouchers: Order Details -> Other References must be D/Delivery.
                    if not _is_delivery_voucher(voucher):
                        logger.info(
                            f"[SKIPPED] Invoice {data['invoice_no']} (party: {data['party_ledger_name'] or 'N/A'}): "
                            f"Other References is not Delivery"
                        )
                        stats['skipped'] += 1
                        continue

                    if not data.get('items_valid'):
                        logger.info(
                            f"[SKIPPED] Invoice {data['invoice_no']} (party: {data['party_ledger_name'] or 'N/A'}): "
                            f"a product has no Nos quantity"
                        )
                        stats['skipped'] += 1
                        continue

                    existing = conn.execute(
                        """SELECT id FROM invoices
                           WHERE company_id = ? AND IFNULL(voucher_type_name, '') = IFNULL(?, '') AND invoice_no = ?""",
                        (company_id, data['voucher_type_name'], data['invoice_no']),
                    ).fetchone()

                    invoice_id = db.upsert_invoice(
                        conn,
                        company_id=company_id,
                        invoice_no=data['invoice_no'],
                        voucher_type_name=data['voucher_type_name'],
                        voucher_date=data['voucher_date'],
                        party_ledger_name=data['party_ledger_name'],
                        tally_guid=data['tally_guid'],
                        reference=data['reference'],
                        total_amount=data['total_amount'],
                        tax_amount=data['tax_amount'],
                        data=data['data'],
                    )
                    db.replace_invoice_items(conn, invoice_id=invoice_id, items=data['items'])
                    conn.commit()

                    if existing:
                        stats['updated'] += 1
                        action = 'UPDATED'
                    else:
                        stats['new_saved'] += 1
                        action = 'NEW'

                    logger.info(
                        f"[{action}] Invoice {data['invoice_no']} | Type={data['voucher_type_name']} | "
                        f"Date={data['voucher_date'] or 'N/A'} | Party={data['party_ledger_name'] or 'N/A'} | "
                        f"Items={len(data['items'])} | Total={data['total_amount']:.2f} | Tax={data['tax_amount']:.2f}"
                    )

                except Exception as e:
                    logger.error(f"[ERROR] Failed to save invoice '{voucher.get('VOUCHERNUMBER', '?')}': {e}", exc_info=True)
                    stats['errors'] += 1

        except Exception as e:
            logger.error(f"[ERROR] Failed to process company '{company_name}': {e}", exc_info=True)
            stats['errors'] += 1
            import traceback as _tb
            create_auto_ticket(
                api_base_url=config.CATALYTICS_API_BASE,
                subject='Sales Invoice Fetch: company fetch failed',
                description=(
                    f'Failed to fetch sales invoices for company "{company_name}".\n\n'
                    + _tb.format_exc()
                ),
                entity_id=config.ENTITY_ID,
                priority=2,
                category=11,
                error_code='INVOICE_FETCH_COMPANY_ERROR',
            )

    logger.info(f"\n{'='*60}")
    logger.info("SALES INVOICE FETCH SUMMARY")
    logger.info(f"{'='*60}")
    logger.info(f"Total Fetched from Tally:  {stats['total_fetched']}")
    logger.info(f"New Invoices Saved:         {stats['new_saved']}")
    logger.info(f"Updated:                    {stats['updated']}")
    logger.info(f"Skipped (no number):        {stats['skipped']}")
    logger.info(f"Errors:                     {stats['errors']}")
    logger.info(f"{'='*60}")

    try:
        total_in_db = conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0]
        by_type = conn.execute(
            "SELECT voucher_type_name, COUNT(*) FROM invoices GROUP BY voucher_type_name"
        ).fetchall()
        logger.info(f"Total Invoices in DB: {total_in_db}")
        logger.info(f"Invoices by Voucher Type: {{{', '.join(f'{r[0]}: {r[1]}' for r in by_type)}}}")
    except Exception:
        pass

    conn.close()
    return stats


if __name__ == '__main__':
    try:
        logger.info("=" * 60)
        logger.info("KRR AIR GAS - SALES INVOICE FETCH")
        logger.info(f"Started at: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        logger.info("=" * 60)

        result = fetch_sales_invoices_from_all_companies()
        logger.info("\n[OK] Sales invoice fetch completed successfully")

    except Exception as e:
        logger.error(f"\n[FAIL] Sales invoice fetch failed: {e}", exc_info=True)
        import traceback as _tb
        create_auto_ticket(
            api_base_url=config.CATALYTICS_API_BASE,
            subject='Sales Invoice Fetch: unhandled exception during fetch run',
            description=_tb.format_exc(),
            entity_id=config.ENTITY_ID,
            priority=1,
            category=11,
            error_code='INVOICE_FETCH_CRASH',
        )
        exit(1)
