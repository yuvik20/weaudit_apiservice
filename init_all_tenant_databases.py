#!/usr/bin/env python3
"""
Initialize all active tenant databases (schema + tables, including extended classification rows 10-22).
Requires CONTROL_DATABASE_URL (or DATABASE_URL) so we can read the tenant list.
Run from the APIService root: python init_all_tenant_databases.py
"""

import os
import sys

# Ensure project root is on path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dotenv import load_dotenv
load_dotenv()

from init_database import init_tenant_database
from apps.db.control_base import control_engine
from apps.db.control_models import Tenant
from sqlalchemy.orm import Session

def main():
    with Session(control_engine) as session:
        tenants = session.query(Tenant).filter(Tenant.is_active == True).all()
    if not tenants:
        print("No active tenants found in control DB.")
        return 0
    print(f"Found {len(tenants)} active tenant(s). Initializing each tenant DB...")
    ok = 0
    for t in tenants:
        print(f"  Tenant id={t.id} slug={t.slug} ... ", end="", flush=True)
        try:
            if init_tenant_database(t.db_url):
                print("OK")
                ok += 1
            else:
                print("FAILED")
        except Exception as e:
            print(f"ERROR: {e}")
    print(f"Done. {ok}/{len(tenants)} tenant DBs initialized successfully.")
    return 0 if ok == len(tenants) else 1

if __name__ == "__main__":
    sys.exit(main())
