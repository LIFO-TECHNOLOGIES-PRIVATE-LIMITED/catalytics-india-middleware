import tally_client
from typing import Any, Dict, List, Optional


def _load_client():
    return tally_client


def get_companies(url: Optional[str] = None) -> List[Dict[str, Any]]:
    client = _load_client()
    return client.get_companies(url)


def get_ledgers(company_name: str, url: Optional[str] = None) -> List[Dict[str, Any]]:
    client = _load_client()
    return client.get_ledgers(company_name, url)


def get_sundry_debtors(company_name: str, url: Optional[str] = None) -> List[Dict[str, Any]]:
    """Get only Sundry Debtor ledgers (customers) - more efficient than get_ledgers"""
    client = _load_client()
    return client.get_sundry_debtors(company_name, url)


def get_stock_items(company_name: str, url: Optional[str] = None) -> List[Dict[str, Any]]:
    client = _load_client()
    return client.get_stock_items(company_name, url)


def get_delivery_notes(
    company_name: str,
    url: Optional[str] = None,
    from_date: str = "20240101",
    to_date: str = "20991231",
) -> List[Dict[str, Any]]:
    client = _load_client()
    return client.get_delivery_notes(company_name, url, from_date, to_date)


def get_sales_invoices(
    company_name: str,
    url: Optional[str] = None,
    from_date: str = "20240101",
    to_date: str = "20991231",
) -> List[Dict[str, Any]]:
    client = _load_client()
    return client.get_sales_invoices(company_name, url, from_date, to_date)


def extract_nos_quantity(qty_str: Optional[str], description: Optional[str] = None) -> Optional[float]:
    """Return the Nos (cylinder count) from a Tally quantity string (or the "<N> CYL"
    count in the per-line description as a fallback), or None if absent."""
    return _load_client().extract_nos_quantity(qty_str, description)


def get_ledger_by_name(company_name: str, ledger_name: str, url: Optional[str] = None) -> Optional[Dict[str, Any]]:
    client = _load_client()
    return client.get_ledger_by_name(company_name, ledger_name, url)


def get_stock_item_by_name(company_name: str, item_name: str, url: Optional[str] = None) -> Optional[Dict[str, Any]]:
    client = _load_client()
    return client.get_stock_item_by_name(company_name, item_name, url)
