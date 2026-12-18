"""
Sync customers to Catalytics using tally-customer-payload endpoint.
Reads from 'customers' table (populated by fetch_customers.py).
Matches arasan_gas sync_to_catalytics.sync_customers() logic.
"""
import argparse
import json
import logging
import logging.handlers
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional
import os
import sys

ROOT_DIR = os.path.abspath(os.path.dirname(__file__))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import requests
import config as cfg
from config import config, BASE_DIR
from db import Database
from logging_utils import setup_logging, DatedDailyFileHandler
from sync_catalytics import create_auto_ticket

DEFAULT_ENV_PATH = cfg.resolve_env_path(os.path.dirname(__file__))
logger = logging.getLogger("tally_sync_customers")


def _attach_file_handler():
    log_path = Path(str(BASE_DIR)) / 'logs' / 'customer_sync.log'
    log_path.parent.mkdir(parents=True, exist_ok=True)
    for handler in logger.handlers:
        if getattr(handler, 'name', '') == 'customer_sync_file':
            return
    fh = DatedDailyFileHandler(log_path, encoding='utf-8')
    fh.name = 'customer_sync_file'
    fh.setLevel(logging.INFO)
    fh.setFormatter(logging.Formatter('[%(asctime)s] [%(levelname)s] %(message)s', '%Y-%m-%d %H:%M:%S'))
    logger.addHandler(fh)


_attach_file_handler()


@dataclass
class SyncConfig:
    db_path: str
    api_base_url: str
    api_key: Optional[str]
    entity_id: Optional[int]
    company: Optional[str]
    batch_size: int
    limit: int
    max_attempts: int
    dry_run: bool
    log_level: str
    log_json: bool
    log_file: Optional[str]


def _build_ledger_from_customer(customer_row) -> Optional[Dict[str, Any]]:
    """
    Extract ledger data from customer row's data_json.
    Returns the stored Tally ledger dict (uppercase keys), or None.
    """
    data_json = customer_row['data_json']
    if not data_json:
        return None
    try:
        stored = json.loads(data_json)
        if isinstance(stored, dict) and (stored.get('NAME') or stored.get('LEDGERNAME')):
            return stored
    except Exception:
        pass
    return None


def _clean_gstin(ledger: Dict[str, Any]) -> None:
    """Strip leading colon from GSTIN fields (Tally sometimes prefixes with ':')."""
    for gst_key in ('GSTIN', 'PARTYGSTIN', 'gstin'):
        if isinstance(ledger.get(gst_key), str) and ledger[gst_key].startswith(':'):
            ledger[gst_key] = ledger[gst_key].lstrip(':')
    for gst_detail in ledger.get('LEDGSTREGDETAILS_LIST', []):
        if isinstance(gst_detail, dict):
            val = gst_detail.get('GSTIN', '')
            if isinstance(val, str) and val.startswith(':'):
                gst_detail['GSTIN'] = val.lstrip(':')


def build_config(args: argparse.Namespace) -> SyncConfig:
    env_path = getattr(args, 'config', None) or DEFAULT_ENV_PATH
    cfg.load_env_file(env_path)
    # Use SQLITE_DB_PATH for master data (customers table), not TALLY_DB_PATH (DC tables)
    db_path = cfg.config.SQLITE_DB_PATH or ""
    if db_path and not os.path.isabs(db_path):
        db_path = str(Path(ROOT_DIR) / db_path)
    return SyncConfig(
        db_path=db_path,
        api_base_url=args.api_base_url or cfg.get_env("CATALYTICS_API_BASE_URL") or "",
        api_key=getattr(args, 'api_key', None) or cfg.get_env("CATALYTICS_API_KEY"),
        entity_id=args.entity_id or cfg.get_env_int("CATALYTICS_ENTITY_ID"),
        company=args.company or cfg.get_env("TALLY_COMPANY"),
        batch_size=args.batch_size or cfg.get_env_int("SYNC_BATCH_SIZE", 10) or 10,
        limit=args.limit or cfg.get_env_int("SYNC_LIMIT", 200) or 200,
        max_attempts=args.max_attempts or cfg.get_env_int("SYNC_MAX_ATTEMPTS", 5) or 5,
        dry_run=bool(args.dry_run) or cfg.get_env_bool("SYNC_DRY_RUN", False),
        log_level=args.log_level or cfg.get_env("LOG_LEVEL", "INFO"),
        log_json=bool(args.log_json) or cfg.get_env_bool("LOG_JSON", False),
        log_file=args.log_file or cfg.get_env("LOG_FILE"),
    )


def run_once(config: SyncConfig) -> Dict[str, int]:
    setup_logging(level=config.log_level, json_output=config.log_json, file_path=config.log_file)

    if not config.db_path or not config.api_base_url:
        raise ValueError("db_path and api_base_url are required")

    db = Database(config.db_path)
    customers = db.get_unsynced_customers(config.limit)

    logger.info("=" * 60)
    logger.info("CUSTOMER SYNC")
    logger.info("=" * 60)
    logger.info(f"Found {len(customers)} unsynced customers")

    if not customers:
        logger.info("No customers to sync")
        db.close()
        return {'sent': 0, 'ok': 0, 'failed': 0}

    _base = config.api_base_url.rstrip('/')
    endpoint = (_base + '/tally-customer-payload/') if _base.endswith('/import') else (_base + '/import/tally-customer-payload/')
    # Payload endpoints use AllowAny permission â€” no auth header needed
    headers = {'Content-Type': 'application/json'}

    total_sent = 0
    total_ok = 0
    total_fail = 0
    failed_items = []
    pending = []  # (customer_id, name, ledger) built below, then sent in batches

    for customer in customers:
        customer_id = customer['id']
        name = (customer['name'] or '').strip()
        company = customer['tally_company']

        try:
            logger.info(f"Syncing customer '{name}' (company: {company})...")

            ledger = _build_ledger_from_customer(customer)

            if not ledger:
                raise ValueError(f"No ledger data in data_json for '{name}' â€” re-run fetch_customers.py")

            # Clean GSTIN fields
            _clean_gstin(ledger)

            # Normalize NAME
            if isinstance(ledger.get('NAME'), str):
                ledger['NAME'] = ledger['NAME'].strip()

            # Enrich ledger with all extracted fields from the customer row
            # This ensures the latest fetched data is sent even if data_json is stale
            gstin = (customer['gstin'] or '').strip()
            if gstin:
                ledger['PARTYGSTIN'] = gstin
                ledger['GSTIN'] = gstin

            phone = (customer['phone'] or '').strip()
            if phone:
                ledger['MOBILE'] = phone

            email = (customer['email'] or '').strip()
            if email:
                ledger['EMAIL'] = email

            state = (customer['state'] or '').strip()
            if state:
                ledger['STATENAME'] = state
                if not ledger.get('STATE'):
                    ledger['STATE'] = state

            pincode = (customer['pincode'] or '').strip()
            if pincode:
                ledger['PINCODE'] = pincode

            address = (customer['address'] or '').strip()
            if address:
                ledger['PRIMARY_ADDRESS'] = address
                if not ledger.get('ADDRESSES'):
                    ledger['ADDRESSES'] = [address]

            delivery_addresses_json = customer['delivery_addresses_json']
            if delivery_addresses_json:
                try:
                    delivery_addresses = json.loads(delivery_addresses_json)
                    if isinstance(delivery_addresses, list) and delivery_addresses:
                        ledger['DELIVERY_ADDRESSES'] = delivery_addresses
                except Exception:
                    pass

            tally_guid = (customer['tally_guid'] or '').strip()
            if tally_guid:
                ledger['GUID'] = tally_guid

            # Keep a per-row audit of this customer's single-ledger request form.
            single_payload = {'entity_id': config.entity_id, 'ledger': ledger}
            if config.company:
                single_payload['company_name'] = config.company
            try:
                db.execute(
                    "UPDATE customers SET sync_request_json = ? WHERE id = ?",
                    (json.dumps(single_payload), customer_id)
                )
            except Exception as _e:
                logger.warning(f"Could not save sync_request_json for '{name}': {_e}")

            if config.dry_run:
                logger.info(f"Dry-run: would send customer '{name}'")
                db.mark_customer_sync_failed(customer_id, 'dry_run')
                continue

            # Defer the send — customers go out in batches (below).
            pending.append((customer_id, name, ledger))

        except Exception as e:
            logger.error(f"Error preparing customer '{name}': {e}", exc_info=True)
            db.mark_customer_sync_failed(customer_id, str(e))
            failed_items.append(f"'{name}': {e}")
            total_fail += 1

    # ---- Batched + parallel send ----
    # Each HTTP request carries up to `batch_size` customers; the backend processes
    # each ledger atomically and returns an ordered results list. Requests are sent
    # concurrently (SYNC_WORKERS at a time) because the backend's per-customer DB
    # work, not the network, is the bottleneck. Worker threads only POST+parse; all
    # SQLite result-marking stays on the main thread (writes are single-threaded).
    batch_size = max(1, int(getattr(config, 'batch_size', 50) or 50))
    workers = max(1, cfg.get_env_int("SYNC_WORKERS", 6) or 6)
    batches = [pending[i:i + batch_size] for i in range(0, len(pending), batch_size)]

    def _post_customer_batch(_chunk):
        """Worker thread: POST one batch, return [(id, name, ok, detail), ...]."""
        _request = {'entity_id': config.entity_id, 'ledgers': [c[2] for c in _chunk]}
        if config.company:
            _request['company_name'] = config.company
        try:
            _resp = requests.post(endpoint, json=_request, headers=headers, timeout=180)
        except Exception as _e:
            return [(cid, nm, False, str(_e)) for cid, nm, _ in _chunk]
        if _resp.status_code not in (200, 201):
            _m = f"HTTP {_resp.status_code}"
            try:
                _m = f"{_m} - {_resp.json().get('message', _resp.text[:200])}"
            except Exception:
                pass
            return [(cid, nm, False, _m) for cid, nm, _ in _chunk]
        try:
            _result = _resp.json()
        except Exception as _e:
            return [(cid, nm, False, f"bad JSON: {_e}") for cid, nm, _ in _chunk]
        if _result.get('status') != 'success':
            _m = f"API non-success: {_result.get('message')}"
            return [(cid, nm, False, _m) for cid, nm, _ in _chunk]
        _results = (_result.get('data') or {}).get('results') or []
        _out = []
        for _i, (cid, nm, _led) in enumerate(_chunk):
            _r = _results[_i] if _i < len(_results) else {}
            _st = (_r.get('status') or '').lower()
            if _st in ('created', 'updated'):
                _out.append((cid, nm, True, json.dumps(_r)))
            else:
                _emsg = (f"{_r.get('error_type', '')}: "
                         f"{_r.get('error_details') or _r.get('message', '')}").strip(': ') or _st or 'not created/updated'
                _out.append((cid, nm, False, _emsg))
        return _out

    if batches:
        logger.info("Syncing %d customers in %d batch(es) of up to %d (%d parallel)...",
                    len(pending), len(batches), batch_size, workers)
    with ThreadPoolExecutor(max_workers=workers) as _ex:
        for _outcomes in _ex.map(_post_customer_batch, batches):
            for _cid, _cname, _ok, _detail in _outcomes:
                total_sent += 1
                if _ok:
                    db.mark_customer_synced(_cid, None, _detail)
                    total_ok += 1
                else:
                    db.mark_customer_sync_failed(_cid, _detail)
                    failed_items.append(f"'{_cname}': {_detail}")
                    total_fail += 1

    logger.info("-" * 60)
    logger.info("CUSTOMER SYNC SUMMARY")
    logger.info(f"Total: {total_sent + total_fail}")
    logger.info(f"OK: {total_ok}")
    logger.info(f"Failed: {total_fail}")
    logger.info("-" * 60)

    db.close()

    # Auto-ticket: raise a support ticket if all sent customers failed
    if total_sent > 0 and total_fail > 0 and total_ok == 0:
        create_auto_ticket(
            api_base_url=config.api_base_url,
            subject='Customer Sync: all customers failed to sync',
            description=(
                f'Customer sync run completed with {total_sent} customers sent but 0 succeeded.\n'
                f'Failed: {total_fail}\n\n'
                f'Errors:\n' + '\n'.join(failed_items[:20])
            ),
            entity_id=config.entity_id,
            priority=1,
            category=11,
            error_code='CUSTOMER_SYNC_ALL_FAILED',
        )

    return {'sent': total_sent, 'ok': total_ok, 'failed': total_fail}


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync customers to Catalytics.")
    parser.add_argument("--config", help="Path to .env file")
    parser.add_argument("--db-path", help="SQLite database path (unused, SQLITE_DB_PATH used instead)")
    parser.add_argument("--api-base-url", help="Catalytics base URL")
    parser.add_argument("--api-key", help="API key (X-API-Key)")
    parser.add_argument("--entity-id", type=int, help="Entity ID")
    parser.add_argument("--company", help="Company name")
    parser.add_argument("--batch-size", type=int, default=10)
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--max-attempts", type=int, default=5)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--log-level")
    parser.add_argument("--log-json", action="store_true")
    parser.add_argument("--log-file")
    args = parser.parse_args()

    sync_config = build_config(args)
    try:
        run_once(sync_config)
    except Exception as exc:
        logger.exception("Customer sync run failed")
        create_auto_ticket(
            api_base_url=sync_config.api_base_url,
            subject='Customer Sync: unhandled exception during sync run',
            description=traceback.format_exc(),
            entity_id=sync_config.entity_id,
            priority=1,
            category=11,
            error_code='CUSTOMER_SYNC_CRASH',
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

