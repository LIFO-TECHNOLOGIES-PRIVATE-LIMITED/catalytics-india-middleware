"""
Configuration loader for BHOX Middleware
Handles multi-company Tally configuration
"""
import os
import sys
import shutil
from pathlib import Path
from dotenv import load_dotenv

# Determine base directory (works both as script and as frozen .exe)
if getattr(sys, 'frozen', False):
    # Running as PyInstaller .exe ??? files live next to the executable
    BASE_DIR = Path(sys.executable).parent
else:
    BASE_DIR = Path(__file__).parent

# Load .env file
env_path = BASE_DIR / '.env'
env_example_path = BASE_DIR / '.env.example'

if not env_path.exists() and env_example_path.exists():
    try:
        shutil.copyfile(env_example_path, env_path)
        print(f"[INFO] Created .env from template at: {env_path}")
    except Exception as e:
        print(f"[WARNING] Could not create .env from .env.example: {e}")

load_dotenv(env_path)


def _safe_db_name(name: str) -> str:
    """Sanitize a string for use as a filename (no spaces/special chars)."""
    name = name.strip().lower()
    name = name.replace(" ", "_")
    for ch in '<>:"/\\|?*':
        name = name.replace(ch, "_")
    return name


def _normalize_sqlite_db_path(raw: str | None) -> str:
    """
    Resolve SQLITE_DB_PATH from .env into an absolute path.

    Rules (same as CO_middleware):
      - If the value is empty / not set → default to {ENTITY_NAME}.sqlite in BASE_DIR
      - If the value is a directory (or ends with / or \\) → append {ENTITY_NAME}.sqlite
      - If the value has no file extension → treat as directory, append {ENTITY_NAME}.sqlite
      - Relative paths are resolved against BASE_DIR
      - Parent directories are created if missing
      - If the file does not exist yet, it is created (empty) so that Database() can open it
    """
    entity_name = os.getenv('ENTITY_NAME', 'bhox')
    safe_name = _safe_db_name(entity_name) + ".sqlite"

    value = (raw or "").strip()
    if not value:
        # No env value → default beside the app
        return str(BASE_DIR / safe_name)

    ends_with_sep = value.endswith("/") or value.endswith("\\")

    p = Path(value)
    if not p.is_absolute():
        p = BASE_DIR / value

    # If it points at a directory (existing or trailing slash) → append derived name
    try:
        if ends_with_sep or (p.exists() and p.is_dir()):
            p = p / safe_name
    except Exception:
        if ends_with_sep:
            p = p / safe_name

    # If no extension → treat as directory, append derived name
    if p.suffix == "":
        p = p / safe_name

    # Ensure parent dirs exist and touch the file if new
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        if not p.exists():
            p.touch()
    except Exception:
        pass

    return str(p)


def _normalize_tally_db_path(raw: str | None) -> str:
    '''Normalize TALLY_DB_PATH overrides (mirrors CO_middleware behaviour).'''
    value = (raw or "").strip()
    if not value:
        return ""

    company_name = os.getenv('TALLY_COMPANY') or os.getenv('ENTITY_NAME', 'bhox')
    safe_name = _safe_db_name(company_name) + ".sqlite"

    ends_with_sep = value.endswith('/') or value.endswith('\\')
    p = Path(value)
    if not p.is_absolute():
        p = BASE_DIR / value

    try:
        if ends_with_sep or (p.exists() and p.is_dir()):
            p = p / safe_name
    except Exception:
        if ends_with_sep:
            p = p / safe_name

    if p.suffix == "":
        p = p / safe_name

    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        if not p.exists():
            p.touch()
    except Exception:
        pass

    return str(p)


def _resolve_database_paths() -> tuple[str, str]:
    '''Return the paths used for SQLITE_DB_PATH and TALLY_DB_PATH.'''
    sqlite_path = _normalize_sqlite_db_path(os.getenv('SQLITE_DB_PATH'))
    tally_path = _normalize_tally_db_path(os.getenv('TALLY_DB_PATH'))
    if tally_path:
        sqlite_path = tally_path
    else:
        tally_path = sqlite_path
    return sqlite_path, tally_path


class Config:
    """Configuration class for BHOX Middleware"""

    # Entity Configuration
    ENTITY_NAME = os.getenv('ENTITY_NAME', 'bhox')
    ENTITY_ID = int(os.getenv('ENTITY_ID', '25'))

    # Default admin user ID for created_by / modified_by in Catalytics backend
    DEFAULT_ADMIN_USER_ID = int(os.getenv('DEFAULT_ADMIN_USER_ID', '55'))

    # Default filling station (used when invoice has empty godown/location)
    DEFAULT_FILLING_STATION = os.getenv('DEFAULT_FILLING_STATION', 'Main Warehouse')
    DEFAULT_FILLING_STATION_ID = os.getenv('DEFAULT_FILLING_STATION_ID', '1')

    # Catalytics Backend API
    # Prefer CO-canonical name CATALYTICS_API_BASE_URL, fall back to BHOX's CATALYTICS_API_BASE.
    CATALYTICS_API_BASE = os.getenv('CATALYTICS_API_BASE_URL', os.getenv('CATALYTICS_API_BASE', 'http://localhost:8000'))
    CATALYTICS_API_KEY = os.getenv('CATALYTICS_API_KEY', '')

    # Tally Configuration
    TALLY_URL = os.getenv('TALLY_URL', 'http://localhost:9000/')

    # Multi-Company Configuration
    TALLY_COMPANIES = {
        'COMPANY_1': os.getenv('TALLY_COMPANY_1', ''),
        'COMPANY_2': os.getenv('TALLY_COMPANY_2', ''),
        'COMPANY_3': os.getenv('TALLY_COMPANY_3', ''),
        'COMPANY_4': os.getenv('TALLY_COMPANY_4', ''),
    }

    # Active Companies
    TALLY_COMPANY_ACTIVE = os.getenv('TALLY_COMPANY_ACTIVE', 'COMPANY_1').split(',')

    # Sync Configuration
    # Prefer CO-canonical name FETCH_SYNC_INTERVAL_SECONDS, fall back to BHOX's SYNC_INTERVAL_SECONDS.
    SYNC_INTERVAL_SECONDS = int(os.getenv('FETCH_SYNC_INTERVAL_SECONDS', os.getenv('SYNC_INTERVAL_SECONDS', '30')))
    FETCH_CUSTOMERS_INTERVAL_MINUTES = int(os.getenv('FETCH_CUSTOMERS_INTERVAL_MINUTES', '10'))
    FETCH_PRODUCTS_INTERVAL_MINUTES = int(os.getenv('FETCH_PRODUCTS_INTERVAL_MINUTES', '10'))
    # New automation intervals
    FETCH_MASTER_INTERVAL_MINUTES = int(os.getenv('FETCH_MASTER_INTERVAL_MINUTES', os.getenv('FETCH_CUSTOMERS_INTERVAL_MINUTES', '10')))
    FETCH_INVOICES_INTERVAL_MINUTES = int(os.getenv('FETCH_INVOICES_INTERVAL_MINUTES', '10'))
    SYNC_INVOICES_INTERVAL_SECONDS = int(os.getenv('SYNC_INVOICES_INTERVAL_SECONDS', os.getenv('FETCH_SYNC_INTERVAL_SECONDS', os.getenv('SYNC_INTERVAL_SECONDS', '30'))))
    SYNC_MASTER_INTERVAL_MINUTES = int(os.getenv('SYNC_MASTER_INTERVAL_MINUTES', '5'))
    # SYNC_BATCH_SIZE removed — all unsynced records are synced in one pass
    # Prefer CO-canonical name SYNC_WORKERS, fall back to BHOX's CUSTOMER_SYNC_WORKERS.
    CUSTOMER_SYNC_WORKERS = int(os.getenv('SYNC_WORKERS', os.getenv('CUSTOMER_SYNC_WORKERS', '10')))  # concurrent threads for customer sync


    # Invoice Fetch Configuration
    # Start date for invoice fetching (YYYYMMDD format)
    # If empty, defaults to today
    INVOICE_FETCH_START_DATE = os.getenv('INVOICE_FETCH_START_DATE', '')

    @classmethod
    def reload_from_env(cls):
        """
        Re-read .env file and refresh runtime-configurable settings.
        Call this at the start of any long-running operation (fetch, sync)
        so that changes to .env take effect without restarting the dashboard.
        """
        load_dotenv(env_path, override=True)
        
        # Refresh sensitive API and DB settings
        cls.CATALYTICS_API_KEY = os.getenv('CATALYTICS_API_KEY', cls.CATALYTICS_API_KEY)
        cls.CATALYTICS_API_BASE = os.getenv('CATALYTICS_API_BASE_URL', os.getenv('CATALYTICS_API_BASE', cls.CATALYTICS_API_BASE))
        cls.POSTGRES_DB = os.getenv('POSTGRES_DB', cls.POSTGRES_DB)
        cls.ENTITY_ID = int(os.getenv('ENTITY_ID', str(cls.ENTITY_ID)))
        cls.ENTITY_NAME = os.getenv('ENTITY_NAME', cls.ENTITY_NAME)
        sql_path, tally_path = _resolve_database_paths()
        cls.SQLITE_DB_PATH = sql_path
        cls.TALLY_DB_PATH = tally_path

        cls.INVOICE_FETCH_START_DATE = os.getenv('INVOICE_FETCH_START_DATE', '')
        cls.SYNC_INTERVAL_SECONDS = int(os.getenv('FETCH_SYNC_INTERVAL_SECONDS', os.getenv('SYNC_INTERVAL_SECONDS', '30')))
        cls.FETCH_CUSTOMERS_INTERVAL_MINUTES = int(os.getenv('FETCH_CUSTOMERS_INTERVAL_MINUTES', '10'))
        cls.FETCH_PRODUCTS_INTERVAL_MINUTES = int(os.getenv('FETCH_PRODUCTS_INTERVAL_MINUTES', '10'))
        cls.FETCH_MASTER_INTERVAL_MINUTES = int(os.getenv('FETCH_MASTER_INTERVAL_MINUTES', os.getenv('FETCH_CUSTOMERS_INTERVAL_MINUTES', '10')))
        cls.FETCH_INVOICES_INTERVAL_MINUTES = int(os.getenv('FETCH_INVOICES_INTERVAL_MINUTES', '10'))
        cls.SYNC_INVOICES_INTERVAL_SECONDS = int(os.getenv('SYNC_INVOICES_INTERVAL_SECONDS', os.getenv('FETCH_SYNC_INTERVAL_SECONDS', os.getenv('SYNC_INTERVAL_SECONDS', '30'))))
        cls.SYNC_MASTER_INTERVAL_MINUTES = int(os.getenv('SYNC_MASTER_INTERVAL_MINUTES', '5'))
        # SYNC_BATCH_SIZE removed — all unsynced records are synced in one pass
        cls.CUSTOMER_SYNC_WORKERS = int(os.getenv('SYNC_WORKERS', os.getenv('CUSTOMER_SYNC_WORKERS', '10')))
        cls.DEFAULT_ADMIN_USER_ID = int(os.getenv('DEFAULT_ADMIN_USER_ID', '55'))
        cls.DEFAULT_FILLING_STATION = os.getenv('DEFAULT_FILLING_STATION', 'Main Warehouse')
        cls.DEFAULT_FILLING_STATION_ID = os.getenv('DEFAULT_FILLING_STATION_ID', '1')
        cls.MASTER_SYNC_TIME = os.getenv('MASTER_SYNC_TIME', cls.MASTER_SYNC_TIME)
        cls.MASTER_SYNC_FAILURE_RETRY_MINUTES = int(os.getenv('MASTER_SYNC_FAILURE_RETRY_MINUTES', str(cls.MASTER_SYNC_FAILURE_RETRY_MINUTES)))
        cls.INVOICE_FETCH_SYNC_LOOP_SECONDS = int(os.getenv('FETCH_SYNC_INTERVAL_SECONDS', os.getenv('INVOICE_FETCH_SYNC_LOOP_SECONDS', '20')))
        cls.AUTOMATION_RESTART_SLEEP_SECONDS = int(os.getenv('AUTOMATION_RESTART_SLEEP_SECONDS', '2'))
        cls.INVOICE_BATCH_SLEEP_SECONDS = int(os.getenv('INVOICE_BATCH_SLEEP_SECONDS', '2'))
        cls.LOOP_ERROR_RECOVERY_SECONDS = int(os.getenv('LOOP_ERROR_RECOVERY_SECONDS', '10'))
        cls.DAILY_MASTER_ERROR_WAIT_SECONDS = int(os.getenv('DAILY_MASTER_ERROR_WAIT_SECONDS', '60'))
        cls.API_TIMEOUT_INVOICE_SYNC = int(os.getenv('API_TIMEOUT_INVOICE_SYNC', '180'))
        cls.API_TIMEOUT_BATCH_SYNC = int(os.getenv('API_TIMEOUT_BATCH_SYNC', '120'))
        cls.API_TIMEOUT_SHORT = int(os.getenv('API_TIMEOUT_SHORT', '10'))
        cls.TALLY_TIMEOUT_VOUCHER = int(os.getenv('TALLY_TIMEOUT_VOUCHER', '300'))
        cls.TALLY_TIMEOUT_LEDGER = int(os.getenv('TALLY_TIMEOUT_LEDGER', '30'))
        cls.TALLY_CHECK_TIMEOUT = int(os.getenv('TALLY_CHECK_TIMEOUT', '5'))
        cls.CATALYTICS_CHECK_TIMEOUT = int(os.getenv('CATALYTICS_CHECK_TIMEOUT', '2'))
        cls.POSTGRES_CONNECT_TIMEOUT = int(os.getenv('POSTGRES_CONNECT_TIMEOUT', '10'))
        return cls.INVOICE_FETCH_START_DATE

    @classmethod
    def get_invoice_fetch_start_date(cls):
        """
        Always read INVOICE_FETCH_START_DATE fresh from .env.
        Returns the date string (YYYYMMDD) or empty string.
        """
        load_dotenv(env_path, override=True)
        return os.getenv('INVOICE_FETCH_START_DATE', '')

    # Invoice delivery-reference filter
    # Set false if Tally invoices don't use BASICORDERREF / OTHERREFERENCE
    REQUIRE_DELIVERY_REF = os.getenv('REQUIRE_DELIVERY_REF', 'true').lower() == 'true'

    # Verification Settings
    VERIFY_AFTER_SYNC = os.getenv('VERIFY_AFTER_SYNC', 'true').lower() == 'true'
    VERIFY_RETRY_COUNT = int(os.getenv('VERIFY_RETRY_COUNT', '3'))
    VERIFY_RETRY_DELAY_SECONDS = float(os.getenv('VERIFY_RETRY_DELAY_SECONDS', '1'))
    VERIFY_TIMEOUT_SECONDS = int(os.getenv('VERIFY_TIMEOUT_SECONDS', '10'))
    RUN_DAILY_AUDIT = os.getenv('RUN_DAILY_AUDIT', 'true').lower() == 'true'
    AUDIT_TIME = os.getenv('AUDIT_TIME', '02:00')

    # Daily master sync time (HH:MM) — fetch + sync all customers & products once per day
    MASTER_SYNC_TIME = os.getenv('MASTER_SYNC_TIME', '02:00')
    MASTER_SYNC_FAILURE_RETRY_MINUTES = int(os.getenv('MASTER_SYNC_FAILURE_RETRY_MINUTES', '30'))

    # ── Loop / sleep timings ─────────────────────────────────────────────────
    # How often the combined invoice fetch+sync loop runs (seconds)
    INVOICE_FETCH_SYNC_LOOP_SECONDS = int(os.getenv('FETCH_SYNC_INTERVAL_SECONDS', os.getenv('INVOICE_FETCH_SYNC_LOOP_SECONDS', '20')))
    # Cooldown after automation restart (seconds)
    AUTOMATION_RESTART_SLEEP_SECONDS = int(os.getenv('AUTOMATION_RESTART_SLEEP_SECONDS', '2'))
    # Wait between Tally batch requests in invoice fetch (seconds)
    INVOICE_BATCH_SLEEP_SECONDS = int(os.getenv('INVOICE_BATCH_SLEEP_SECONDS', '2'))
    # Error-recovery wait in invoice fetch+sync loop (seconds)
    LOOP_ERROR_RECOVERY_SECONDS = int(os.getenv('LOOP_ERROR_RECOVERY_SECONDS', '10'))
    # Error-recovery wait in daily master loop (seconds)
    DAILY_MASTER_ERROR_WAIT_SECONDS = int(os.getenv('DAILY_MASTER_ERROR_WAIT_SECONDS', '60'))

    # ── API request timeouts ─────────────────────────────────────────────────
    # Catalytics POST timeout for invoice DC sync (seconds)
    API_TIMEOUT_INVOICE_SYNC = int(os.getenv('API_TIMEOUT_INVOICE_SYNC', '180'))
    # Catalytics POST timeout for customer/product batch sync (seconds)
    API_TIMEOUT_BATCH_SYNC = int(os.getenv('API_TIMEOUT_BATCH_SYNC', '120'))
    # Catalytics GET timeout for filling-station / health lookups (seconds)
    API_TIMEOUT_SHORT = int(os.getenv('API_TIMEOUT_SHORT', '10'))
    # Tally voucher (Day Book) fetch timeout (seconds)
    TALLY_TIMEOUT_VOUCHER = int(os.getenv('TALLY_TIMEOUT_VOUCHER', '300'))
    # Tally ledger fetch timeout (seconds)
    TALLY_TIMEOUT_LEDGER = int(os.getenv('TALLY_TIMEOUT_LEDGER', '30'))
    # Tally connection-check timeout in dashboard (seconds)
    TALLY_CHECK_TIMEOUT = int(os.getenv('TALLY_CHECK_TIMEOUT', '5'))
    # Catalytics connection-check timeout in dashboard (seconds)
    CATALYTICS_CHECK_TIMEOUT = int(os.getenv('CATALYTICS_CHECK_TIMEOUT', '2'))
    # PostgreSQL connect timeout for direct DB operations (seconds)
    POSTGRES_CONNECT_TIMEOUT = int(os.getenv('POSTGRES_CONNECT_TIMEOUT', '10'))

    # Database — resolved via _normalize_sqlite_db_path (see CO_middleware pattern)
    _sqlite_path, _tally_path = _resolve_database_paths()
    SQLITE_DB_PATH = _sqlite_path
    TALLY_DB_PATH = _tally_path

    # PostgreSQL (optional)
    POSTGRES_HOST = os.getenv('POSTGRES_HOST', 'localhost')
    POSTGRES_PORT = int(os.getenv('POSTGRES_PORT', '5432'))
    POSTGRES_DB = os.getenv('POSTGRES_DB', 'bhox')
    POSTGRES_USER = os.getenv('POSTGRES_USER', 'postgres')
    POSTGRES_PASSWORD = os.getenv('POSTGRES_PASSWORD', '')

    # Logging
    LOG_LEVEL = os.getenv('LOG_LEVEL', 'INFO')
    LOG_FILE = str(BASE_DIR / os.getenv('LOG_FILE', 'logs/bhox.log'))
    LOG_MAX_BYTES = int(os.getenv('LOG_MAX_BYTES', '10485760'))
    LOG_BACKUP_COUNT = int(os.getenv('LOG_BACKUP_COUNT', '5'))

    # Product Type Mapping (stock item name parsing)
    # Format in .env: CYL:CYLINDER,PLT:PALLET,TNK:TANK,CON:CONTAINER
    PRODUCT_TYPE_MAP = {}
    _raw_type_map = os.getenv('PRODUCT_TYPE_MAP', 'CYL:CYLINDER,PLT:PALLET,TNK:TANK,CON:CONTAINER')
    for _pair in _raw_type_map.split(','):
        _pair = _pair.strip()
        if ':' in _pair:
            _code, _full = _pair.split(':', 1)
            PRODUCT_TYPE_MAP[_code.strip().upper()] = _full.strip()

    # Web UI
    WEB_UI_PORT = int(os.getenv('WEB_UI_PORT', '8787'))
    WEB_UI_HOST = os.getenv('WEB_UI_HOST', 'localhost')

    @classmethod
    def get_active_companies(cls):
        """
        Get list of active Tally company names

        Returns:
            list: List of active company names
        """
        active_companies = []

        for key in cls.TALLY_COMPANY_ACTIVE:
            key = key.strip()
            if not key:
                continue
            if key not in cls.TALLY_COMPANIES:
                import logging
                logging.getLogger(__name__).warning(
                    f"[CONFIG] Company key '{key}' is listed in TALLY_COMPANY_ACTIVE "
                    f"but is not a valid slot (expected COMPANY_1..COMPANY_4). Skipping."
                )
                continue
            company_name = cls.TALLY_COMPANIES[key]
            if not company_name:
                import logging
                logging.getLogger(__name__).warning(
                    f"[CONFIG] Company key '{key}' is listed in TALLY_COMPANY_ACTIVE "
                    f"but TALLY_{key} is blank or not set in .env. Skipping."
                )
                continue
            active_companies.append(company_name)

        return active_companies

    @classmethod
    def get_company_key(cls, company_name):
        """
        Get company key (COMPANY_1, COMPANY_2, etc.) from company name

        Args:
            company_name: Full company name

        Returns:
            str: Company key or None
        """
        for key, name in cls.TALLY_COMPANIES.items():
            if name == company_name:
                return key
        return None

    @classmethod
    def get_product_type_codes(cls):
        """Get list of recognized product type codes, e.g. ['CYL', 'PLT', 'TNK', 'CON']"""
        return list(cls.PRODUCT_TYPE_MAP.keys())

    @classmethod
    def get_product_type_name(cls, code):
        """Get full product type name from code, e.g. 'CYL' -> 'CYLINDER'"""
        return cls.PRODUCT_TYPE_MAP.get(code.strip().upper(), None)

    @classmethod
    def validate(cls):
        """Validate configuration"""
        errors = []
        # Keep API key optional to match CO_middleware behavior.
        # Sync layer already sends Authorization header only when key is present.

        if not cls.get_active_companies():
            errors.append("No active Tally companies configured")

        if not cls.PRODUCT_TYPE_MAP:
            errors.append("PRODUCT_TYPE_MAP is empty — no product types configured")

        if errors:
            raise ValueError(f"Configuration errors: {', '.join(errors)}")

        return True


# Create global config instance
config = Config()


if __name__ == '__main__':
    # Test configuration
    print("=== BHOX Middleware Configuration ===")
    print(f"Entity: {config.ENTITY_NAME} (ID: {config.ENTITY_ID})")
    print(f"Catalytics API: {config.CATALYTICS_API_BASE}")
    print(f"Tally URL: {config.TALLY_URL}")
    print(f"\nConfigured Companies:")
    for key, name in config.TALLY_COMPANIES.items():
        active = "ACTIVE" if key in config.TALLY_COMPANY_ACTIVE else "INACTIVE"
        print(f"  {key}: {name} [{active}]")
    print(f"\nActive Companies: {config.get_active_companies()}")
    print(f"\nSync Configuration:")
    print(f"  Sync Interval: {config.SYNC_INTERVAL_SECONDS}s")
    print(f"  Invoice Fetch Start Date: {config.INVOICE_FETCH_START_DATE or 'Today (not configured)'}")
    print(f"\nProduct Type Mapping ({len(config.PRODUCT_TYPE_MAP)} types):")
    for code, full_name in config.PRODUCT_TYPE_MAP.items():
        print(f"  ({code}) -> {full_name}")
    print(f"\nVerify After Sync: {config.VERIFY_AFTER_SYNC}")
    print(f"SQLite DB: {config.SQLITE_DB_PATH}")
