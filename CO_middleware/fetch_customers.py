"""
Fetch all customers (all ledger groups) from all active Tally companies.
Implements duplicate prevention based on customer name (first-come-first-served).
"""
import json
import logging
import logging.handlers
from logging_utils import DatedDailyFileHandler
import os
from pathlib import Path
from datetime import datetime

import sys
ROOT_DIR = os.path.abspath(os.path.dirname(__file__))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import config as cfg
from config import config, BASE_DIR
from db import Database
import tally_api
from sync_catalytics import create_auto_ticket

logging.basicConfig(
    level=logging.INFO,
    format='[%(asctime)s] [%(levelname)s] %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)
logger = logging.getLogger(__name__)


def _attach_file_handler():
    log_path = Path(str(BASE_DIR)) / 'logs' / 'customer_fetch.log'
    log_path.parent.mkdir(parents=True, exist_ok=True)
    for handler in logger.handlers:
        if getattr(handler, 'name', '') == 'customer_fetch_file':
            return
    fh = DatedDailyFileHandler(log_path, encoding='utf-8')
    fh.name = 'customer_fetch_file'
    fh.setLevel(logging.INFO)
    fh.setFormatter(logging.Formatter('[%(asctime)s] [%(levelname)s] %(message)s', '%Y-%m-%d %H:%M:%S'))
    logger.addHandler(fh)


_attach_file_handler()


def _normalize_customer_name(raw_name: str) -> str:
    """Normalize customer name: collapse internal whitespace (same as arasan)."""
    return ' '.join((raw_name or '').split())


def _map_ledger_to_customer(ledger: dict, company_name: str) -> dict:
    """Map raw Tally ledger dict (UPPERCASE keys) to customer data dict."""
    name = _normalize_customer_name(ledger.get('NAME') or ledger.get('LEDGERNAME') or '')
    guid = (ledger.get('GUID') or ledger.get('MASTERID') or ledger.get('REMOTEID') or '').strip()

    # GST: parse_ledgers_full already normalises to GSTIN
    gstin = (ledger.get('GSTIN') or ledger.get('GSTREGISTRATIONNUMBER') or
             ledger.get('PARTYGSTIN') or ledger.get('GSTREGISTRATION') or '').strip()
    if gstin.startswith(':'):
        gstin = gstin.lstrip(':')

    pan = (ledger.get('PAN') or ledger.get('INCOMETAXNUMBER') or
           ledger.get('PANCARDNUMBER') or ledger.get('PANNUMBER') or '').strip()

    # State / pincode: parse_ledgers_full normalises to STATE and PINCODE
    state = (ledger.get('STATE') or ledger.get('STATENAME') or
             ledger.get('PRIORSTATENAME') or ledger.get('LEDSTATENAME') or '').strip()
    pincode = (ledger.get('PINCODE') or ledger.get('PINCODENO') or
               ledger.get('LEDGERPINCODE') or '').strip()

    # Phone: parse_ledgers_full normalises to MOBILE
    phone = (ledger.get('MOBILE') or ledger.get('LEDGERMOBILE') or
             ledger.get('LEDPHONE') or ledger.get('PHONE') or
             ledger.get('MOBILENO') or ledger.get('PHONENUMBER') or '').strip()

    email = (ledger.get('EMAIL') or ledger.get('LEDGEREMAIL') or
             ledger.get('EMAILID') or '').strip()

    # Primary address: parse_ledgers_full sets PRIMARY_ADDRESS from LEDMAILINGDETAILS.LIST
    address = (ledger.get('PRIMARY_ADDRESS') or '').strip()
    if not address:
        addresses = ledger.get('ADDRESSES')
        if isinstance(addresses, list) and addresses:
            address = ', '.join(str(a) for a in addresses if a)
        else:
            address = (ledger.get('MAILINGNAME') or '').strip()

    # Delivery addresses: list of dicts with name/address/state/pincode/gstin.
    # These come from Tally's "multiple mailing details" (LEDMULTIADDRESSLIST).
    _multi = list(ledger.get('DELIVERY_ADDRESSES') or [])
    delivery_addresses = list(_multi)

    def _norm_addr(a):
        return ''.join((a or '').split()).lower()

    _billing_country = (ledger.get('COUNTRY') or ledger.get('COUNTRYOFRESIDENCE') or 'India').strip() or 'India'

    if address and _multi:
        # Multi-address customer: also include the primary (billing) address as an
        # EXTRA delivery address, so an order delivered to the billing address has it
        # available. Use an EMPTY name so the backend stores the raw address line with
        # NO label prefix (e.g. "NO26,-B/14,North Phase,..." — not "Billing Address, ...").
        # An empty name also avoids the name-prefix de-dupe colliding with a mailing
        # address that happens to carry the customer name. Skip if it already matches
        # one of the mailing addresses (by normalized text).
        _existing_norm = {
            _norm_addr(d.get('address'))
            for d in _multi
            if isinstance(d, dict)
        }
        if _norm_addr(address) not in _existing_norm:
            delivery_addresses.append({
                'name': '',
                'address': address,
                'state': state,
                'country': _billing_country,
                'pincode': pincode,
                'gstin': gstin,
            })
    elif address and not _multi:
        # No multiple mailing details: the billing address IS the single delivery
        # address. Keep the legacy behaviour (name = customer name) so it matches/
        # updates any previously-synced single delivery row — no duplicate.
        delivery_addresses = [{
            'name': name,
            'address': address,
            'state': state,
            'country': _billing_country,
            'pincode': pincode,
            'gstin': gstin,
        }]

    # ALTERID: Tally's master alteration counter — increments on ANY edit to the
    # ledger (name, GST, phone, address, …). Used for reliable change detection.
    alter_id = str(ledger.get('ALTERID') or '').strip()

    # Compact data_json: store ONLY the keys the sync layer + backend actually read,
    # not the entire raw Tally ledger. The full ledger (returned by NATIVEMETHOD=*)
    # carries heavy nested lists (bill-wise outstanding, opening balances, language
    # names, closing-balance history, …) that are never consumed — storing them per
    # customer is what balloons memory/DB on a ~1500-customer fetch. The whitelist
    # below is the union of every ledger key read by sync_customers.py and the
    # backend import service (tally_customer_payload.py); DELIVERY_ADDRESSES is kept
    # so change-detection and re-sync still work, and LEDGSTREGDETAILS_LIST is kept
    # for the backend's GST fallback + sync's _clean_gstin.
    _KEEP_KEYS = (
        'NAME', 'LEDGERNAME', 'NAMEOFLEDGER', 'PARENT', 'PARENTNAME',
        'GUID', 'MASTERID', 'REMOTEALTGUID', 'REMOTEID', 'ALTERID',
        'PAN', 'INCOMETAXNUMBER', 'PANNUMBER',
        'COUNTRY', 'COUNTRYNAME', 'COUNTRYOFRESIDENCE',
        'GSTIN', 'PARTYGSTIN', 'GSTREGISTRATION',
        'MOBILE', 'LEDGERMOBILE', 'PHONENUMBER',
        'EMAIL', 'LEDGEREMAIL', 'EMAILID',
        'STATE', 'STATENAME', 'LEDSTATENAME', 'PRIORSTATENAME',
        'PINCODE', 'LEDGERPINCODE',
        'PRIMARY_ADDRESS', 'ADDRESSES', 'MAILINGADDRESS', 'MAILINGNAME',
        'DELIVERY_ADDRESSES', 'MATCH_BY_NAME', 'LEDGSTREGDETAILS_LIST',
    )
    compact = {k: ledger[k] for k in _KEEP_KEYS if k in ledger}

    return {
        'tally_guid': guid,
        'name': name,
        'tally_company': company_name,
        'gstin': gstin,
        'pan': pan,
        'address': address,
        'state': state,
        'city': '',
        'pincode': pincode,
        'phone': phone,
        'email': email,
        'delivery_addresses_json': json.dumps(delivery_addresses) if delivery_addresses else None,
        'alter_id': alter_id,
        'data_json': json.dumps(compact),
    }


def _upsert_one_ledger(db, ledger: dict, company_name: str, stats: dict) -> None:
    """Insert or update ONE customer from a full Tally ledger dict.

    Shared by the full fetch and the incremental fetch so both behave identically
    (name-first lookup, GUID fallback, first-come-first-served duplicate handling).
    Mutates `stats` counters.
    """
    import json as _json
    customer_name = _normalize_customer_name(ledger.get('NAME') or ledger.get('LEDGERNAME') or '')
    if not customer_name:
        logger.warning("Skipping customer with empty name")
        return

    guid = (ledger.get('GUID') or ledger.get('MASTERID') or ledger.get('REMOTEID') or '').strip()

    # Name-based lookup (primary unique key); GUID lookup only if name didn't match.
    existing = db.customer_exists(customer_name)
    if not existing and guid:
        existing = db.customer_exists_by_guid(guid)

    if existing:
        owner_company = existing['tally_company']
        active_companies = set(config.get_active_companies() or [])
        # Re-own the customer (and update it) when it is owned by the SAME active
        # company OR by a company that is NO LONGER active — e.g. last financial
        # year's company name (`CHENNAI OXYGEN 2025-26`) after you rename
        # TALLY_COMPANY to the new year (`…2026-2027`) in .env. Only a DIFFERENT,
        # still-ACTIVE company is a genuine duplicate (multi-company safety) and is
        # skipped. This makes a manual financial-year rollover re-fetch all existing
        # customers (with delivery addresses + billing) instead of skipping them.
        if owner_company == company_name or owner_company not in active_companies:
            if owner_company != company_name:
                logger.info(
                    "[RE-OWN] '%s' moved from inactive company '%s' to active '%s' "
                    "(financial-year rollover)", customer_name, owner_company, company_name)
            try:
                customer_data = _map_ledger_to_customer(ledger, company_name)
                db.update_customer(existing['id'], customer_data)
                da_count = len(customer_data.get('delivery_addresses_json') and _json.loads(customer_data['delivery_addresses_json']) or [])
                logger.info(
                    f"[UPDATED] '{customer_name}' "
                    f"(company: {company_name}, GUID: {guid or 'N/A'}, "
                    f"GSTIN: {customer_data.get('gstin') or 'N/A'}, "
                    f"phone: {customer_data.get('phone') or 'N/A'}, "
                    f"email: {customer_data.get('email') or 'N/A'}, "
                    f"state: {customer_data.get('state') or 'N/A'}, "
                    f"pincode: {customer_data.get('pincode') or 'N/A'}, "
                    f"delivery_addresses: {da_count})"
                )
                stats['updated'] += 1
            except Exception as e:
                logger.error(f"[ERROR] Failed to update customer '{customer_name}': {e}", exc_info=True)
                stats['errors'] += 1
        else:
            logger.warning(
                f"[DUPLICATE SKIPPED] '{customer_name}' "
                f"(owned by active company {owner_company}, attempted by {company_name})"
            )
            db.log_duplicate(
                entity_type='customer',
                entity_name=customer_name,
                tally_company=company_name,
                owned_by_company=owner_company,
                details=f"GUID: {guid or 'N/A'}, GSTIN: {ledger.get('GSTREGISTRATIONNUMBER', 'N/A')}",
            )
            stats['duplicates_skipped'] += 1
        return

    try:
        customer_data = _map_ledger_to_customer(ledger, company_name)
        db.insert_customer(customer_data)
        da_count = len(customer_data.get('delivery_addresses_json') and _json.loads(customer_data['delivery_addresses_json']) or [])
        logger.info(
            f"[NEW CUSTOMER] '{customer_name}' saved "
            f"(company: {company_name}, GUID: {customer_data.get('tally_guid') or 'N/A'}, "
            f"GSTIN: {customer_data.get('gstin') or 'N/A'}, "
            f"phone: {customer_data.get('phone') or 'N/A'}, "
            f"email: {customer_data.get('email') or 'N/A'}, "
            f"state: {customer_data.get('state') or 'N/A'}, "
            f"pincode: {customer_data.get('pincode') or 'N/A'}, "
            f"delivery_addresses: {da_count})"
        )
        stats['new_saved'] += 1
    except Exception as e:
        logger.error(f"[ERROR] Failed to save customer '{customer_name}': {e}", exc_info=True)
        stats['errors'] += 1


def fetch_customers_from_all_companies():
    """
    Fetch all customers (all ledger groups) from all active Tally companies.
    First-come-first-served duplicate prevention by customer name.
    """
    db = Database(config.SQLITE_DB_PATH)
    active_companies = config.get_active_companies()

    if not active_companies:
        logger.error("No active Tally companies configured")
        return {'total_fetched': 0, 'new_saved': 0, 'duplicates_skipped': 0, 'errors': 0}

    logger.info(f"Starting customer fetch from {len(active_companies)} companies")
    logger.info(f"Active companies: {', '.join(active_companies)}")

    overall_stats = {'total_fetched': 0, 'new_saved': 0, 'updated': 0, 'duplicates_skipped': 0, 'errors': 0}

    for company_name in active_companies:
        company_key = config.get_company_key(company_name)
        logger.info(f"\n{'='*60}")
        logger.info(f"Processing: {company_name} ({company_key})")
        logger.info(f"{'='*60}")

        try:
            ledgers = tally_api.get_ledgers(company_name, config.TALLY_URL)
            overall_stats['total_fetched'] += len(ledgers)

            if not ledgers:
                logger.warning(f"No customers fetched from {company_name}")
                continue

            logger.info(f"Fetched {len(ledgers)} customers from Tally")

            for ledger in ledgers:
                _upsert_one_ledger(db, ledger, company_name, overall_stats)

            # Free the big ledgers list before the next company and reclaim memory
            # promptly, so a multi-company fetch doesn't accumulate RAM.
            del ledgers
            import gc as _gc
            _gc.collect()

        except Exception as e:
            logger.error(f"[ERROR] Failed to process company '{company_name}': {e}", exc_info=True)
            overall_stats['errors'] += 1
            import traceback as _tb
            create_auto_ticket(
                api_base_url=config.CATALYTICS_API_BASE,
                subject='Customer Fetch: company fetch failed',
                description=(
                    f'Failed to fetch customers for company "{company_name}".\n\n'
                    + _tb.format_exc()
                ),
                entity_id=config.ENTITY_ID,
                priority=2,
                category=11,
                error_code='CUSTOMER_FETCH_COMPANY_ERROR',
            )

    logger.info(f"\n{'='*60}")
    logger.info("CUSTOMER FETCH SUMMARY")
    logger.info(f"{'='*60}")
    logger.info(f"Total Fetched from Tally:  {overall_stats['total_fetched']}")
    logger.info(f"New Customers Saved:        {overall_stats['new_saved']}")
    logger.info(f"Updated (same company):     {overall_stats['updated']}")
    logger.info(f"Duplicates Skipped:         {overall_stats['duplicates_skipped']}")
    logger.info(f"Errors:                     {overall_stats['errors']}")
    logger.info(f"{'='*60}")

    db_stats = db.get_statistics()
    logger.info(f"Total Customers in DB: {db_stats['total_customers']}")
    logger.info(f"Synced Customers:      {db_stats['synced_customers']}")
    logger.info(f"Customers by Company:  {db_stats['customers_by_company']}")

    # ALTERID coverage — confirm Tally's ALTERID is flowing into local customer rows.
    try:
        _cov = db.query(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN alter_id IS NOT NULL AND alter_id != '' THEN 1 ELSE 0 END) AS with_alter "
            "FROM customers"
        )
        _samp = db.query(
            "SELECT name, alter_id FROM customers WHERE alter_id IS NOT NULL AND alter_id != '' LIMIT 1"
        )
        logger.info(
            "[ALTERID] customers with alter_id: %s/%s%s",
            (_cov['with_alter'] or 0) if _cov else 0,
            (_cov['total'] or 0) if _cov else 0,
            f" (sample: {_samp['name']}={_samp['alter_id']})" if _samp else "",
        )
    except Exception as _e:
        logger.warning("[ALTERID] customer coverage check failed: %s", _e)

    db.close()
    return overall_stats


def fetch_customers_incremental():
    """
    Incremental customer fetch — only pull FULL details for customers that actually
    changed in Tally, instead of the heavy all-fields export of every ledger.

    1. Pull a TINY Name+ALTERID list for all ledgers (cheap for Tally + middleware).
    2. Compare each ledger's ALTERID to the stored alter_id. Unchanged → skip (no work).
    3. For the changed/new few: if the count is small, full-fetch each individually
       (get_ledger_by_name); if many changed, fall back to one bulk get_ledgers (one
       Tally request is cheaper than dozens of per-ledger requests + cooldowns).

    On a normal day 0 customers change, so this is just ONE tiny query — no heavy
    export, no CPU spike, no hang. Returns the same stats shape as the full fetch
    (+ 'unchanged_skipped').
    """
    import gc as _gc
    db = Database(config.SQLITE_DB_PATH)
    active_companies = config.get_active_companies()
    if not active_companies:
        logger.error("No active Tally companies configured")
        return {'total_fetched': 0, 'new_saved': 0, 'updated': 0,
                'unchanged_skipped': 0, 'duplicates_skipped': 0, 'errors': 0}

    threshold = cfg.get_env_int("CUSTOMER_INCREMENTAL_FULL_THRESHOLD", 5) or 5
    stats = {'total_fetched': 0, 'new_saved': 0, 'updated': 0,
             'unchanged_skipped': 0, 'duplicates_skipped': 0, 'errors': 0}

    logger.info("Starting INCREMENTAL customer fetch from %d companies (full-fetch threshold=%d)",
                len(active_companies), threshold)

    # Preload stored alter_id once (name-normalized + guid), so change detection is
    # in-memory instead of a DB query per ledger.
    _norm = lambda s: ''.join((s or '').split())
    stored_by_name, stored_by_guid = {}, {}
    try:
        for r in db.query_all("SELECT name, tally_guid, alter_id FROM customers"):
            a = str(r['alter_id'] or '')
            stored_by_name[_norm(r['name'])] = a
            if r['tally_guid']:
                stored_by_guid[str(r['tally_guid']).strip()] = a
    except Exception as e:
        logger.warning("Incremental: could not preload stored alter_ids: %s", e)

    for company_name in active_companies:
        try:
            lite = tally_api.get_ledgers_lite(company_name, config.TALLY_URL)
            stats['total_fetched'] += len(lite)
            logger.info("Incremental: %d ledgers listed from %s", len(lite), company_name)

            changed_names = []
            for l in lite:
                name = _normalize_customer_name(l.get('NAME') or l.get('LEDGERNAME') or '')
                if not name:
                    continue
                alter = str(l.get('ALTERID') or '').strip()
                guid = (l.get('GUID') or l.get('MASTERID') or l.get('REMOTEID') or '').strip()
                stored = stored_by_name.get(_norm(name))
                if stored is None and guid:
                    stored = stored_by_guid.get(guid)
                if stored is None:
                    changed_names.append(name)            # NEW customer
                elif not stored or stored != alter:
                    changed_names.append(name)            # ALTERID changed (or none stored yet)
                else:
                    stats['unchanged_skipped'] += 1       # unchanged → no fetch, no work

            del lite
            _gc.collect()

            if not changed_names:
                logger.info("Incremental: no customer changes in %s — nothing to fetch", company_name)
                continue

            logger.info("Incremental: %d changed/new customers in %s", len(changed_names), company_name)

            if len(changed_names) > threshold:
                # Too many to fetch one-by-one (each Tally call has a cooldown); a single
                # bulk export is cheaper. Process only the changed ones.
                logger.info("Incremental: >%d changed — using one bulk fetch", threshold)
                ledgers = tally_api.get_ledgers(company_name, config.TALLY_URL)
                changed_set = {_norm(n) for n in changed_names}
                for ledger in ledgers:
                    nm = _normalize_customer_name(ledger.get('NAME') or ledger.get('LEDGERNAME') or '')
                    if _norm(nm) in changed_set:
                        _upsert_one_ledger(db, ledger, company_name, stats)
                del ledgers
                _gc.collect()
            else:
                for name in changed_names:
                    ledger = tally_api.get_ledger_by_name(company_name, name, config.TALLY_URL)
                    if not ledger:
                        logger.warning("Incremental: '%s' not found in Tally for %s", name, company_name)
                        stats['errors'] += 1
                        continue
                    _upsert_one_ledger(db, ledger, company_name, stats)

        except Exception as e:
            logger.error("[ERROR] Incremental fetch failed for company '%s': %s", company_name, e, exc_info=True)
            stats['errors'] += 1

    logger.info("INCREMENTAL CUSTOMER FETCH SUMMARY: new=%d updated=%d unchanged=%d dup=%d errors=%d",
                stats['new_saved'], stats['updated'], stats['unchanged_skipped'],
                stats['duplicates_skipped'], stats['errors'])
    db.close()
    return stats


def fetch_customers_smart():
    """Dispatcher: incremental fetch when CUSTOMER_FETCH_INCREMENTAL=true (default),
    else the full all-ledgers fetch. Callers (daily automation, manual button) use
    this so the light path is the default without changing their code."""
    if cfg.get_env_bool("CUSTOMER_FETCH_INCREMENTAL", True):
        return fetch_customers_incremental()
    return fetch_customers_from_all_companies()


if __name__ == '__main__':
    try:
        logger.info("=" * 60)
        logger.info("CHENNAI OXYGEN - CUSTOMER FETCH")
        logger.info(f"Started at: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        logger.info("=" * 60)

        stats = fetch_customers_from_all_companies()
        logger.info("\n✓ Customer fetch completed successfully")

    except Exception as e:
        logger.error(f"\n✗ Customer fetch failed: {e}", exc_info=True)
        import traceback as _tb
        create_auto_ticket(
            api_base_url=config.CATALYTICS_API_BASE,
            subject='Customer Fetch: unhandled exception during fetch run',
            description=_tb.format_exc(),
            entity_id=config.ENTITY_ID,
            priority=1,
            category=11,
            error_code='CUSTOMER_FETCH_CRASH',
        )
        exit(1)
