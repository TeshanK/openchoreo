"""Summarize RCA reports. Args: 'latest [N]' or a report id."""
import asyncio, json, sys
sys.path.insert(0, "/app")
from sqlalchemy import select, desc
from src.clients.backend.sql_backend import get_sql_backend, rca_reports

async def main():
    b = get_sql_backend()
    if sys.argv[1] == "latest":
        n = int(sys.argv[2]) if len(sys.argv) > 2 else 5
        cols = list(rca_reports.c)
        async with b.engine.connect() as conn:
            rows = (await conn.execute(select(rca_reports).order_by(desc(rca_reports.c.timestamp) if hasattr(rca_reports.c, "timestamp") else desc(cols[0])).limit(n))).mappings().fetchall()
        for r in rows:
            print({k: r[k] for k in r.keys() if k not in ("report", "resource")})
        return
    s = await b.get_rca_report(sys.argv[1])
    print("status:", s["status"], "| alert:", s.get("alertId"))
    rep = s.get("report") or {}
    print("summary:", rep.get("summary"))
    res = rep.get("result") or {}
    print("outcome:", res.get("outcome"))
    for i, rc in enumerate(res.get("root_causes") or []):
        comps = sorted({f.get("component") for f in rc.get("supporting_findings", []) if f.get("component")})
        print(f"root_cause[{i}] ({rc.get('confidence')}) {comps}: {rc.get('summary')}")
    for ec in res.get("excluded_causes") or []:
        print("excluded:", json.dumps(ec)[:300])
    for i, a in enumerate((res.get("recommendations") or {}).get("recommended_actions") or []):
        print(f"action[{i}] {a.get('status')}: {a.get('description')[:220]}")
        if a.get("change"):
            print("   change:", json.dumps(a["change"])[:400])
    print("memory_hints:", json.dumps(rep.get("memory_hints"), indent=1))

asyncio.run(main())
