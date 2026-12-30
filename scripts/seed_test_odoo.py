"""Create minimal repeatable seed data in an explicitly named test Odoo database.

This script is deliberately dry-run by default. It performs no ERP write unless
--execute is supplied together with ODOO_TEST_URL, ODOO_TEST_API_KEY, and
ODOO_TEST_DATABASE.
"""

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path

from dotenv import load_dotenv


def odoo_call(base_url: str, api_key: str, database: str, model: str, method: str, payload: dict) -> object:
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}/json/2/{model}/{method}",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"bearer {api_key}",
            "Content-Type": "application/json",
            "X-Odoo-Database": database,
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode("utf-8"))


def main() -> int:
    load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)
    parser = argparse.ArgumentParser()
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()

    base_url = os.environ.get("ODOO_TEST_URL", "").strip()
    api_key = os.environ.get("ODOO_TEST_API_KEY", "").strip()
    database = os.environ.get("ODOO_TEST_DATABASE", "").strip()

    if not args.execute:
        print("Dry run: no ERP write will be performed.")
        print(f"TEST_URL_CONFIGURED={bool(base_url)}")
        print(f"TEST_DATABASE_CONFIGURED={bool(database)}")
        print(f"TEST_API_KEY_CONFIGURED={bool(api_key)}")
        return 0

    if not all((base_url, api_key, database)):
        print(
            "Refusing write: configure ODOO_TEST_URL, ODOO_TEST_API_KEY, and ODOO_TEST_DATABASE.",
            file=sys.stderr,
        )
        return 2
    if "prod" in database.casefold():
        print("Refusing write: database name contains 'prod'.", file=sys.stderr)
        return 2

    partner_ids = odoo_call(
        base_url,
        api_key,
        database,
        "res.partner",
        "search",
        {"domain": [["name", "=", "AgentERP Test Vendor"]], "limit": 2},
    )
    if not isinstance(partner_ids, list):
        print("Odoo returned malformed partner search data.", file=sys.stderr)
        return 1
    if partner_ids:
        print("Seed partner already exists.")
        return 0

    partner_id = odoo_call(
        base_url,
        api_key,
        database,
        "res.partner",
        "create",
        {"vals_list": [{"name": "AgentERP Test Vendor", "supplier_rank": 1, "is_company": True}]},
    )
    print(f"Created test vendor record: {partner_id}")
    return 0
