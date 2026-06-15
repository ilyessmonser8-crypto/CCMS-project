"""One-shot script: import STB_client_list_600.xlsx → bank.db → warehouse.db"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from database import SessionLocal, engine, Base
import models
import etl as etl_mod

Base.metadata.create_all(bind=engine)

XLSX = Path(__file__).parent.parent / "frontend" / "STB_client_list_600.xlsx"

with open(XLSX, "rb") as f:
    content = f.read()


class _FakeUpload:
    filename = "STB_client_list_600.xlsx"


db = SessionLocal()
try:
    result = etl_mod.import_clients_file(_FakeUpload(), content, db, {"user_id": 1, "role": "admin"})
finally:
    db.close()

print(f"Total rows : {result['total_rows']}")
print(f"Created    : {result['created']}")
print(f"Skipped    : {result['skipped']}")
if result["errors"]:
    print(f"\nFirst 10 errors:")
    for e in result["errors"][:10]:
        print(f"  Row {e['ligne']}: {e['client']} — {e['erreur']}")
wr = result["warehouse_refresh"]
print(f"\nWarehouse  : {wr}")
