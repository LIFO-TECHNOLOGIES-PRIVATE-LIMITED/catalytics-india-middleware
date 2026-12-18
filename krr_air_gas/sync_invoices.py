"""
Sync sales invoices to Catalytics using the tally-invoice-payload endpoint.
Reads from the 'invoices' + 'invoice_items' tables (populated by fetch_sales_invoices.py)
and posts full invoice details (header + line items). Mirrors sync_products.py.
"""
import argparse
import json
import logging
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional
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
logger = logging.getLogger("tally_sync_invoices")


def _attach_file_handler():
    log_path = Path(str(BASE_DIR)) / 'logs' / 'invoice_sync.log'
    log_path.parent.mkdir(parents=True, exist_ok=True)
    for handler in logger.handlers:
        if getattr(handler, 'name', '') == 'invoice_sync_file':
            return
    fh = DatedDailyFileHandler(log_path, encoding='utf-8')
    fh.name = 'invoice_sync_file'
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


def build_config(args: argparse.Namespace) -> SyncConfig:
    env_path = getattr(args, 'config', None) or DEFAULT_ENV_PATH
    cfg.load_env_file(env_path)
    # invoices live in the TALLY_DB_PATH file (same single file as master data in KRR)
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


def _build_invoice_payload(db: Database, inv) -> Dict:
    """Build the full-details invoice dict (header + line items) for one invoice row."""
    items = []
    for it in db.get_invoice_items(inv['id']):
        # The per-line "Description of Goods" text is preserved in the line's
        # data_json (key "DESCRIPTION") by the Tally parser; surface it explicitly.
        description = ''
        if it['data_json']:
            try:
                description = (json.loads(it['data_json']).get('DESCRIPTION') or '').strip()
            except Exception:
                description = ''
        items.append({
            'stock_name': it['stock_name'],
            'qty': it['qty'],
            'rate': it['rate'],
            'amount': it['amount'],
            'godown_name': it['godown_name'],
            'description': description,
        })
    raw_voucher = None
    if inv['data_json']:
        try:
            raw_voucher = json.loads(inv['data_json'])
        except Exception:
            raw_voucher = None
    return {
        'invoice_no': inv['invoice_no'],
        'voucher_type_name': inv['voucher_type_name'] or '',
        'voucher_date': inv['voucher_date'] or '',
        'party_ledger_name': inv['party_ledger_name'] or '',
        'tally_guid': inv['tally_guid'] or '',
        'reference': inv['reference'] or '',
        'total_amount': inv['total_amount'] or 0.0,
        'tax_amount': inv['tax_amount'] or 0.0,
        'items': items,
        'raw_voucher': raw_voucher,
    }


def run_once(sync_config: SyncConfig) -> Dict[str, int]:
    setup_logging(level=sync_config.log_level, json_output=sync_config.log_json, file_path=sync_config.log_file)

    if not sync_config.db_path or not sync_config.api_base_url:
        raise ValueError("db_path and api_base_url are required")

    db = Database(sync_config.db_path)
    invoices = db.get_unsynced_invoices(sync_config.limit)

    logger.info("=" * 60)
    logger.info("SALES INVOICE SYNC (tally-invoice-payload)")
    logger.info("=" * 60)
    logger.info(f"Found {len(invoices)} unsynced invoices")

    if not invoices:
        logger.info("No invoices to sync")
        db.close()
        return {'sent': 0, 'ok': 0, 'failed': 0}

    _base = sync_config.api_base_url.rstrip('/')
    endpoint = (_base + '/tally-invoice-payload/') if _base.endswith('/import') else (_base + '/import/tally-invoice-payload/')
    headers = {'Content-Type': 'application/json'}

    total_sent = 0
    total_ok = 0
    total_fail = 0
    failed_items = []

    for inv in invoices:
        invoice_id = inv['id']
        inv_no = inv['invoice_no']
        party = inv['party_ledger_name']

        try:
            logger.info(f"Syncing invoice '{inv_no}' (party: {party})...")

            invoice_dict = _build_invoice_payload(db, inv)
            payload = {
                'entity_id': sync_config.entity_id,
                'invoice': invoice_dict,
                'company_name': sync_config.company,
            }

            logger.info(
                f"  Payload: invoice_no={inv_no}, type={invoice_dict['voucher_type_name']}, "
                f"date={invoice_dict['voucher_date']}, party={party}, "
                f"items={len(invoice_dict['items'])}, total={invoice_dict['total_amount']}, "
                f"tax={invoice_dict['tax_amount']}"
            )

            request_json = json.dumps(payload)
            try:
                db.execute("UPDATE invoices SET sync_request_json = ? WHERE id = ?", (request_json, invoice_id))
            except Exception as _e:
                logger.warning(f"Failed to save sync_request_json for '{inv_no}': {_e}")

            if sync_config.dry_run:
                logger.info(f"Dry-run: would send invoice '{inv_no}'")
                db.mark_invoice_sync_failed(invoice_id, 'dry_run')
                continue

            resp = requests.post(endpoint, json=payload, headers=headers, timeout=30)
            total_sent += 1

            if resp.status_code in (200, 201):
                result = resp.json()
                response_json = json.dumps(result)

                if result.get('status') != 'success':
                    raise ValueError(f"API returned non-success: {result.get('message')}")

                data = result.get('data', {})
                created = data.get('created', 0)
                updated = data.get('updated', 0)
                errors = data.get('errors', 0)

                if errors > 0:
                    results_list = data.get('results', [{}])
                    error_msg = results_list[0].get('message', 'Unknown error') if results_list else 'Unknown error'
                    raise ValueError(f"API error: {error_msg}")

                if created == 0 and updated == 0:
                    raise ValueError("Invoice not created or updated")

                db.mark_invoice_synced(invoice_id, None, response_json)
                total_ok += 1
                logger.info(
                    f"SUCCESS: invoice '{inv_no}' synced "
                    f"(SQLite ID={invoice_id}, status={'created' if created else 'updated'})"
                )
            else:
                error_msg = f"HTTP {resp.status_code}"
                error_response_json = None
                try:
                    error_result = resp.json()
                    error_response_json = json.dumps(error_result)
                    error_msg = f"{error_msg} - {error_result.get('message', resp.text[:200])}"
                except Exception:
                    pass
                logger.error(f"Sync failed for '{inv_no}': {error_msg}")
                db.mark_invoice_sync_failed(invoice_id, error_msg, error_response_json)
                failed_items.append(f"'{inv_no}': {error_msg}")
                total_fail += 1

        except Exception as e:
            logger.error(f"Error syncing invoice '{inv_no}': {e}", exc_info=True)
            db.mark_invoice_sync_failed(invoice_id, str(e))
            failed_items.append(f"'{inv_no}': {e}")
            total_fail += 1

    logger.info("-" * 60)
    logger.info("SALES INVOICE SYNC SUMMARY")
    logger.info(f"Total: {total_sent + total_fail}")
    logger.info(f"OK: {total_ok}")
    logger.info(f"Failed: {total_fail}")
    logger.info("-" * 60)

    db.close()

    if total_sent > 0 and total_fail > 0 and total_ok == 0:
        create_auto_ticket(
            api_base_url=sync_config.api_base_url,
            subject='Invoice Sync: all invoices failed to sync',
            description=(
                f'Invoice sync run completed with {total_sent} invoices sent but 0 succeeded.\n'
                f'Failed: {total_fail}\n\n'
                f'Errors:\n' + '\n'.join(failed_items[:20])
            ),
            entity_id=sync_config.entity_id,
            priority=1,
            category=11,
            error_code='INVOICE_SYNC_ALL_FAILED',
        )

    return {'sent': total_sent, 'ok': total_ok, 'failed': total_fail}


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync sales invoices to Catalytics.")
    parser.add_argument("--config", help="Path to .env file")
    parser.add_argument("--db-path", help="SQLite database path (unused, SQLITE_DB_PATH used instead)")
    parser.add_argument("--api-base-url", help="Catalytics base URL")
    parser.add_argument("--api-key", help="API key (X-API-Key)")
    parser.add_argument("--entity-id", type=int, help="Entity ID")
    parser.add_argument("--company", help="Company name")
    parser.add_argument("--batch-size", type=int, default=1)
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
    except Exception:
        logger.exception("Invoice sync run failed")
        create_auto_ticket(
            api_base_url=sync_config.api_base_url,
            subject='Invoice Sync: unhandled exception during sync run',
            description=traceback.format_exc(),
            entity_id=sync_config.entity_id,
            priority=1,
            category=11,
            error_code='INVOICE_SYNC_CRASH',
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
