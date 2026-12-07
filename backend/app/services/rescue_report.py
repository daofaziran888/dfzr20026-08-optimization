"""救援报送领域服务：通用资源接口的查询/登记骨架，工作流规则见 rescue_workflow。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class RescueReportService(BaseModuleService):
    MODULE = "rescue_report"
    ENTITY = "救援报送"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "报送编号", "事件编号", "电梯编号", "困人时间", "到达时间",
        "解救时间", "派发号", "报送来源", "含上报原件",
    ]
    REQUIRED_FIELDS = ["电梯编号", "困人时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"提交确认": "待确认", "提交救援报送": "已确认", "撤回报送": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回报送"]
