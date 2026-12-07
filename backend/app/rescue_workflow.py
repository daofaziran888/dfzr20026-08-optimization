"""救援记录检索与报修接续工作流。

约束（对应业务规则）：
- 值守员按电梯编号、报困时间窗口、原派发号检索候选救援事件；地址相同、报困时间
  接近或到场区间重叠均不构成匹配，绝不把另一台梯/另一场救援挂进原报修单。
- 一次事故允许有多个报送来源，各自拥有独立报送编号；同一台电梯连续两次报困也是
  各自独立的事件编号。
- 站点补报可更正同事件首次上报误填的派发号，更正采用权威值覆盖、旧值留痕，检索
  结果对旧号给出冲突标记。
- 复访必须从报修登记接续，并随附与上报原件绑定的同次事件认领凭据；只有搜索结果、
  没有上报原件的旧认领不得派出复访。
- 救援查询临时不可用时，检索/事件回查返回 503，但报修登记、站点补报与复访申请
  仍可受理（申请保留为挂起）。
- 复访确认只接受能证实设备、报困时间及实际派往该救援的原派发材料；只凭误填旧派
  发号挂接补报救援一律拒绝。
- 回执重送幂等：同一复访最多受理一次，并可回查实际采用的救援与原派发号。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.rescue_credentials import (
    TIME_FMT,
    claim_credential,
    next_event_id,
    next_report_no,
    parse_dt,
)
from app.store import store

router = APIRouter(prefix="/api", tags=["救援检索与报修接续"])

# 救援查询可用性开关：模拟外部救援查询服务临时不可用。
# 仅影响检索/事件回查等读路径；报修登记、补报与复访申请不依赖该开关。
_availability = {"available": True}


# ---------------------------------------------------------------------------
# 请求契约
# ---------------------------------------------------------------------------
class RescueReportPayload(BaseModel):
    事件编号: str | None = Field(default=None, description="为空表示一场全新事故")
    电梯编号: str = Field(min_length=1)
    困人时间: str = Field(min_length=1, description="YYYY-MM-DD HH:MM")
    到达时间: str | None = None
    解救时间: str | None = None
    派发号: str | None = Field(default=None, description="本次报送填写的派发号")
    报送来源: str = Field(default="站点补报", min_length=1)
    含上报原件: bool = True
    备注: str | None = None


class FollowupPayload(BaseModel):
    救援报送id: int
    认领凭据: str = Field(min_length=1)
    复访说明: str | None = None


class DispatchMaterial(BaseModel):
    派发号: str = Field(min_length=1)
    电梯编号: str = Field(min_length=1)
    困人时间: str = Field(min_length=1)
    派往救援: str = Field(min_length=1, description="实际派往的救援报送编号，如 R1")


class ConfirmPayload(BaseModel):
    原派发材料: DispatchMaterial | None = None


class AvailabilityPayload(BaseModel):
    available: bool


# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------
def _parse_dt(value: str) -> datetime:
    try:
        return parse_dt(value)
    except (ValueError, AttributeError):
        raise HTTPException(422, detail=f"时间格式应为 {TIME_FMT}：{value}")


def _require_available() -> None:
    if not _availability["available"]:
        raise HTTPException(503, detail="救援查询临时不可用，请稍后重试；报修登记仍可受理")


def _find_report(report_id: int) -> dict[str, Any] | None:
    return store.find("rescue_report", report_id)


def _find_followup(followup_id: int) -> dict[str, Any] | None:
    return store.find("followup", followup_id)


def _report_brief(report: dict[str, Any]) -> dict[str, Any]:
    return {
        "报送id": report["id"],
        "报送编号": report["报送编号"],
        "事件编号": report["事件编号"],
        "报送来源": report.get("报送来源", ""),
        "含上报原件": bool(report.get("含上报原件")),
        "认领凭据": claim_credential(report),
    }


# ---------------------------------------------------------------------------
# 救援查询可用性
# ---------------------------------------------------------------------------
@router.get("/rescue/availability")
def get_availability() -> dict[str, Any]:
    return {"available": _availability["available"]}


@router.post("/rescue/availability")
def set_availability(payload: AvailabilityPayload) -> dict[str, Any]:
    _availability["available"] = payload.available
    return {"ok": True, "available": _availability["available"]}


# ---------------------------------------------------------------------------
# 站点补报救援报送（R2 等）：独立编号；同事件补报可更正误填派发号并留痕
# ---------------------------------------------------------------------------
@router.post("/rescue/reports", response_model=dict)
def register_rescue_report(payload: RescueReportPayload) -> dict[str, Any]:
    trapped_dt = _parse_dt(payload.困人时间)
    for field in ("到达时间", "解救时间"):
        value = getattr(payload, field)
        if value:
            _parse_dt(value)

    with store.edit("rescue_report"):
        rows = store.rows("rescue_report")
        report_id = max((int(r["id"]) for r in rows), default=0) + 1
        report_no = next_report_no(rows)

        event_id = payload.事件编号
        siblings = [r for r in rows if r.get("事件编号") == event_id] if event_id else []
        if event_id and not siblings:
            raise HTTPException(404, detail=f"事件 {event_id} 不存在，不能挂接补报")
        if siblings:
            event_elevator = siblings[0]["电梯编号"]
            if event_elevator != payload.电梯编号:
                # 不能把另一台电梯的报送挂进同一场事故。
                raise HTTPException(
                    409,
                    detail=(f"事件 {event_id} 属于电梯 {event_elevator}，"
                            f"与报送电梯 {payload.电梯编号} 不一致，已拒绝挂接"),
                )
        else:
            event_id = next_event_id(rows, trapped_dt)

        report = {
            "id": report_id,
            "status": "已确认",
            "pending": False,
            "abnormal": False,
            "报送编号": report_no,
            "事件编号": event_id,
            "电梯编号": payload.电梯编号,
            "困人时间": payload.困人时间,
            "到达时间": payload.到达时间 or "",
            "解救时间": payload.解救时间 or "",
            "派发号": payload.派发号 or "",
            "派发号历史": [],
            "报送来源": payload.报送来源,
            "含上报原件": payload.含上报原件,
            "报送时间": datetime.now().strftime(TIME_FMT),
            "备注": payload.备注 or "",
        }
        rows.append(report)

        correction = None
        # 同事件补报携带派发号且与权威值不同：判定为更正首次误填，全事件留痕。
        if siblings and payload.派发号:
            authority = siblings[0].get("派发号", "")
            if authority and authority != payload.派发号:
                entry = {
                    "原派发号": authority,
                    "更正后派发号": payload.派发号,
                    "依据报送": report_no,
                    "更正时间": report["报送时间"],
                    "原因": "站点补报更正首次上报误填的派发号",
                }
                for sibling in siblings:
                    sibling["派发号历史"] = [*sibling.get("派发号历史", []), entry]
                    sibling["派发号"] = payload.派发号
                report["派发号历史"] = [entry]
                correction = entry

    return {
        "ok": True,
        "message": "救援报送已受理",
        "report": _report_brief(report),
        "派发号更正": correction,
    }


# ---------------------------------------------------------------------------
# 候选救援检索：严格按电梯 + 报困时间窗口 + 派发号，不做地址/区间模糊合并
# ---------------------------------------------------------------------------
@router.get("/rescue/search", response_model=dict)
def search_rescue(
    电梯编号: str,
    起始: str | None = None,
    结束: str | None = None,
    派发号: str | None = None,
) -> dict[str, Any]:
    _require_available()
    if not 电梯编号.strip():
        raise HTTPException(422, detail="电梯编号为必填检索条件")
    start_dt = _parse_dt(起始) if 起始 else None
    end_dt = _parse_dt(结束) if 结束 else None
    if start_dt and end_dt and start_dt > end_dt:
        raise HTTPException(422, detail="报困时间窗口起始不能晚于结束")

    rows = store.rows("rescue_report")
    candidates = [r for r in rows if r.get("电梯编号") == 电梯编号.strip()]
    if start_dt:
        candidates = [r for r in candidates if _parse_dt(r["困人时间"]) >= start_dt]
    if end_dt:
        candidates = [r for r in candidates if _parse_dt(r["困人时间"]) <= end_dt]
    if 派发号 and 派发号.strip():
        keyword = 派发号.strip()

        def number_seen(report: dict[str, Any]) -> bool:
            values = [report.get("派发号", "")]
            values.extend(h.get("原派发号", "") for h in report.get("派发号历史", []))
            return keyword in values

        candidates = [r for r in candidates if number_seen(r)]

    events: dict[str, list[dict[str, Any]]] = {}
    for report in candidates:
        events.setdefault(report["事件编号"], []).append(report)

    items = []
    for event_id, reports in events.items():
        reports.sort(key=lambda r: r["id"])
        authority = reports[0].get("派发号", "")
        history = [h for r in reports for h in r.get("派发号历史", [])]
        conflict = bool(派发号 and 派发号.strip() and 派发号.strip() != authority)
        items.append({
            "事件编号": event_id,
            "电梯编号": 电梯编号.strip(),
            "困人时间": reports[0]["困人时间"],
            "到达时间": reports[0].get("到达时间", ""),
            "解救时间": reports[0].get("解救时间", ""),
            "权威派发号": authority,
            "历史派发号": [h.get("原派发号", "") for h in history],
            "派发号冲突": conflict,
            "报送来源": [_report_brief(r) for r in reports],
        })

    items.sort(key=lambda item: item["困人时间"])
    return {
        "ok": True,
        "total": len(items),
        "filters": {"电梯编号": 电梯编号.strip(), "起始": 起始, "结束": 结束, "派发号": 派发号},
        "items": items,
        "匹配说明": "仅按电梯编号与报困时间窗口严格匹配，地址相同或到场区间重叠不纳入候选",
    }


# ---------------------------------------------------------------------------
# 事件回查：一次事故的全部报送来源与派发号更正史
# ---------------------------------------------------------------------------
@router.get("/rescue/events/{event_id}", response_model=dict)
def get_event(event_id: str) -> dict[str, Any]:
    _require_available()
    reports = [r for r in store.rows("rescue_report") if r.get("事件编号") == event_id]
    if not reports:
        raise HTTPException(404, detail=f"事件 {event_id} 不存在或已归档")
    reports.sort(key=lambda r: r["id"])
    return {
        "事件编号": event_id,
        "电梯编号": reports[0]["电梯编号"],
        "权威派发号": reports[0].get("派发号", ""),
        "报送来源": [_report_brief(r) for r in reports],
        "派发号更正史": [h for r in reports for h in r.get("派发号历史", [])],
    }


# ---------------------------------------------------------------------------
# 从报修登记接续发起复访：认领凭据 + 同次事件 + 同电梯，回执幂等
# ---------------------------------------------------------------------------
@router.post("/repairs/{repair_id}/followups", response_model=dict)
def create_followup(repair_id: int, payload: FollowupPayload) -> dict[str, Any]:
    repair = store.find("repair", repair_id)
    if repair is None:
        raise HTTPException(404, detail=f"报修记录 {repair_id} 不存在或已归档")
    report = _find_report(payload.救援报送id)
    if report is None:
        raise HTTPException(404, detail=f"救援报送 {payload.救援报送id} 不存在")

    if report["电梯编号"] != repair["电梯编号"]:
        raise HTTPException(
            409,
            detail=(f"救援报送 {report['报送编号']} 属于电梯 {report['电梯编号']}，"
                    f"报修单属于电梯 {repair['电梯编号']}，不能跨电梯挂接复访"),
        )

    expected = claim_credential(report)
    if expected is None:
        raise HTTPException(409, detail="该报送没有上报原件，无法形成同次事件认领凭据，拒绝派出复访")
    if payload.认领凭据 != expected:
        raise HTTPException(
            409,
            detail="认领凭据与上报原件不符；仅凭搜索结果的旧认领不得发起复访",
        )

    with store.edit("followup"):
        rows = store.rows("followup")
        existing = next(
            (r for r in rows
             if r.get("报修id") == repair_id and r.get("救援报送id") == report["id"]),
            None,
        )
        if existing is not None:
            # 同一报修 + 同一救援报送至多受理一次，重复提交返回原回执。
            return {
                "ok": True,
                "message": "该复访申请已受理，返回原回执（幂等）",
                "receipt": _followup_receipt(existing),
            }

        followup = {
            "id": max((int(r["id"]) for r in rows), default=0) + 1,
            "status": "待核对",
            "pending": True,
            "abnormal": False,
            "回执号": "RC-" + uuid4().hex[:10].upper(),
            "报修id": repair_id,
            "救援报送id": report["id"],
            "报送编号": report["报送编号"],
            "事件编号": report["事件编号"],
            "电梯编号": report["电梯编号"],
            "困人时间": report["困人时间"],
            "认领时派发号": report.get("派发号", ""),
            "认领凭据": expected,
            "含上报原件": True,
            "受理次数": 0,
            "复访说明": payload.复访说明 or "",
            "确认材料": None,
        }
        rows.append(followup)

    return {"ok": True, "message": "复访申请已受理，凭回执号可查询或重送",
            "receipt": _followup_receipt(followup)}


def _followup_receipt(followup: dict[str, Any]) -> dict[str, Any]:
    return {
        "复访id": followup["id"],
        "回执号": followup["回执号"],
        "报修id": followup["报修id"],
        "救援报送id": followup["救援报送id"],
        "报送编号": followup.get("报送编号"),
        "事件编号": followup["事件编号"],
        "电梯编号": followup["电梯编号"],
        "困人时间": followup["困人时间"],
        "状态": followup["status"],
        "受理次数": followup.get("受理次数", 0),
    }


def _guard_legacy_claim(followup: dict[str, Any]) -> None:
    """旧认领只有搜索结果、没有上报原件：任何环节都不得派出复访。"""
    if not followup.get("含上报原件") or not followup.get("认领凭据"):
        raise HTTPException(409, detail="旧认领缺少上报原件，不得派出复访，请重新检索并认领")


# ---------------------------------------------------------------------------
# 复访确认：原派发材料裁决；查询不可用且无材料时保留挂起
# ---------------------------------------------------------------------------
@router.post("/followups/{followup_id}/confirm", response_model=dict)
def confirm_followup(followup_id: int, payload: ConfirmPayload) -> dict[str, Any]:
    followup = _find_followup(followup_id)
    if followup is None:
        raise HTTPException(404, detail=f"复访申请 {followup_id} 不存在")
    _guard_legacy_claim(followup)

    # 已确认申请幂等：重复确认直接返回原回执，受理次数不重复累计。
    if followup["status"] == "已确认":
        return {"ok": True, "message": "复访已确认，重复确认不再受理",
                "receipt": _followup_receipt(followup)}

    report = _find_report(followup["救援报送id"])
    if report is None:
        raise HTTPException(404, detail="关联救援报送已不存在，无法确认")

    material = payload.原派发材料
    if material is None:
        if not _availability["available"]:
            # 查询不可用又暂无材料：保留申请挂起，等恢复后核对，不做任何挂接。
            with store.edit("followup"):
                entry = store.find("followup", followup_id)
                entry["status"] = "已挂起"
                entry["pending"] = True
                followup = dict(entry)
            return {"ok": True, "message": "救援查询临时不可用，申请已保留挂起，待恢复后凭原派发材料核对",
                    "receipt": _followup_receipt(followup)}
        raise HTTPException(
            409,
            detail="缺少能证实设备、报困时间及实际派往救援的原派发材料，无法确认复访",
        )

    # 材料必须同时证实：设备、报困时间、实际派往的救援（R1）以及当前权威派发号。
    problems = []
    if material.电梯编号 != followup["电梯编号"]:
        problems.append(f"材料电梯 {material.电梯编号} 与复访电梯 {followup['电梯编号']} 不一致")
    if material.困人时间 != followup["困人时间"]:
        problems.append("材料报困时间与认领救援的困人时间不一致")
    if material.派往救援 != report["报送编号"]:
        problems.append(
            f"材料派往 {material.派往救援}，实际认领救援为 {report['报送编号']}，禁止挂接其他救援"
        )
    if material.派发号 != report.get("派发号", ""):
        problems.append(
            f"材料派发号 {material.派发号} 与权威派发号 {report.get('派发号', '')} 不符"
            "（误填旧号不能作为挂接依据）"
        )
    material_dict = material.model_dump()
    if problems:
        # 拒绝挂接但不终结申请：保留待核对并留存材料痕迹，值守员补正后可再次提交；
        # 申请最终状态只会是已挂起（查询不可用）或已确认（材料通过）。
        with store.edit("followup"):
            entry = store.find("followup", followup_id)
            entry["abnormal"] = True
            entry["确认材料"] = material_dict
        raise HTTPException(409, detail="；".join(problems))

    # 全部核对通过：在写事务内读取最新快照后落库，避免事务外引用不持久化。
    with store.edit("followup"):
        entry = store.find("followup", followup_id)
        entry["status"] = "已确认"
        entry["pending"] = False
        entry["abnormal"] = False
        entry["受理次数"] = entry.get("受理次数", 0) + 1
        entry["确认材料"] = material_dict
        followup = dict(entry)

    # 复访确认后，把实际受理的报修单与救援来源关联，供重新打开报修时核对。
    with store.edit("repair"):
        repair = store.find("repair", followup["报修id"])
        if repair is not None:
            repair["关联救援"] = {
                "救援报送id": report["id"],
                "报送编号": report["报送编号"],
                "事件编号": report["事件编号"],
                "原派发号": report.get("派发号", ""),
                "回执号": followup["回执号"],
            }

    return {"ok": True,
            "message": f"复访已确认，报修单 {followup['报修id']} 已关联救援 {report['报送编号']}",
            "receipt": _followup_receipt(followup)}


# ---------------------------------------------------------------------------
# 回执重送：回查实际采用的救援与原派发号，幂等且最多受理一次
# ---------------------------------------------------------------------------
@router.post("/followups/{followup_id}/replay", response_model=dict)
def replay_followup(followup_id: int) -> dict[str, Any]:
    followup = _find_followup(followup_id)
    if followup is None:
        raise HTTPException(404, detail=f"复访申请 {followup_id} 不存在")
    _guard_legacy_claim(followup)

    report = _find_report(followup["救援报送id"])
    receipt = _followup_receipt(followup)
    receipt.update({
        "实际采用救援": report["报送编号"] if report else None,
        "实际事件编号": report["事件编号"] if report else None,
        "原派发号": report.get("派发号", "") if report else None,
        "认领时派发号": followup.get("认领时派发号", ""),
        "可派出": followup["status"] == "已确认",
    })
    return {"ok": True, "message": "重送为幂等查询，受理次数不重复累计", "receipt": receipt}
