"""复访申请领域服务：通用资源接口只读核对入口，确认/重送规则见 rescue_workflow。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class FollowupService(BaseModuleService):
    MODULE = "followup"
    ENTITY = "复访申请"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "回执号", "报修id", "报送编号", "事件编号", "电梯编号",
        "困人时间", "认领时派发号", "复访说明",
    ]
    REQUIRED_FIELDS = ["回执号", "报修id", "救援报送id"]
    STATUS_ORDER = ["待核对", "已挂起", "已确认", "已拒绝"]
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS: list[str] = []
