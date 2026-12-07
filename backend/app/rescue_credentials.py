"""救援认领凭据与报送编号规则（纯函数，供种子数据与工作流共享）。"""
from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any

TIME_FMT = "%Y-%m-%d %H:%M"


def claim_credential(report: dict[str, Any]) -> str | None:
    """认领凭据与报送原件绑定；没有上报原件的报送不发凭据。"""
    if not report.get("含上报原件"):
        return None
    raw = f"{report['事件编号']}|{report['id']}|上报原件"
    return "CLM-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12].upper()


def next_report_no(rows: list[dict[str, Any]]) -> str:
    used = [int(str(r["报送编号"])[1:]) for r in rows
            if str(r.get("报送编号", "")).startswith("R")
            and str(r["报送编号"])[1:].isdigit()]
    return f"R{max(used, default=0) + 1}"


def next_event_id(rows: list[dict[str, Any]], trapped_dt: datetime) -> str:
    day = trapped_dt.strftime("%Y%m%d")
    prefix = f"EVT-{day}-"
    seq = []
    for r in rows:
        suffix = str(r.get("事件编号", ""))[len(prefix):]
        if str(r.get("事件编号", "")).startswith(prefix) and suffix.isdigit():
            seq.append(int(suffix))
    return f"{prefix}{max(seq, default=0) + 1:02d}"


def parse_dt(value: str) -> datetime:
    return datetime.strptime(value.strip(), TIME_FMT)
