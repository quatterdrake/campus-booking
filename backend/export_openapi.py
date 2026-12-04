"""Write the OpenAPI 3 spec to docs/openapi.json.

    cd backend && python export_openapi.py
CI-friendly: does not need a database or Redis.
"""
import json
from pathlib import Path

from app.main import app

out = Path(__file__).resolve().parent.parent / "docs" / "openapi.json"
spec = app.openapi()
out.write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
ops = sum(1 for path in spec["paths"].values() for method in path)
print(f"wrote {out} ({len(spec['paths'])} paths, {ops} operations, OpenAPI {spec['openapi']})")
