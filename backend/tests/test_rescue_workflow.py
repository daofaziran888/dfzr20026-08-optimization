"""救援记录检索与报修接续工作流测试。

覆盖叙事中的关键约束：
- 按电梯/报困窗口/原派发号检索；同地址、时间接近、到场重叠不串挂
- R1/R2 独立报送编号、同事件多来源回查、派发号更正留痕与检索冲突标记
- 查询不可用时检索 503，但报修登记、补报、复访申请仍受理
- 复访必须凭上报原件认领凭据；无原件旧认领不得派出
- 确认只接受证实设备/困人时间/实际派往 R1 的原派发材料；误填旧号挂 R2 一律拒绝
- 回执重送幂等、最多受理一次；R2 受理不等待本单
"""
import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app.rescue_credentials import claim_credential
from app.seed import SEED_ROWS

R1_CREDENTIAL = claim_credential(SEED_ROWS["rescue_report"][0])


class RescueWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db_dir = tempfile.mkdtemp()
        os.environ["WORKBENCH_DB"] = str(Path(cls.db_dir) / "workbench.sqlite3")
        os.environ["DISPATCH_DB"] = str(Path(cls.db_dir) / "dispatch.sqlite3")
        from app.main import app
        from app import rescue_workflow as rw
        cls.client = TestClient(app)
        cls.rw = rw

    def setUp(self):
        # 每个用例开始恢复救援查询可用性。
        self.rw._availability["available"] = True

    # -- 01 基础数据 --------------------------------------------------------
    def test_01_seed_r1_and_repair(self):
        resp = self.client.get("/api/rescue/events/EVT-20251203-01")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["权威派发号"], "DSP-WRONG-7788")
        self.assertEqual(len(data["报送来源"]), 1)
        self.assertEqual(data["报送来源"][0]["报送编号"], "R1")
        self.assertEqual(data["报送来源"][0]["认领凭据"], R1_CREDENTIAL)

        repair = self.client.get("/api/repair/3").json()
        self.assertEqual(repair["电梯编号"], "TJ-20230002")
        self.assertNotIn("关联救援", repair)

    # -- 02 检索：严格按电梯 + 时间窗口，不按地址/区间模糊 ------------------
    def test_02_search_by_elevator_and_window(self):
        # 同地址另一台梯 TJ-20230006 也有 10:04 报送，不能混进 TJ-20230002 的结果。
        resp = self.client.get("/api/rescue/search", params={
            "电梯编号": "TJ-20230002",
            "起始": "2025-12-03 09:00",
            "结束": "2025-12-03 11:00",
        })
        self.assertEqual(resp.status_code, 200)
        items = resp.json()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["事件编号"], "EVT-20251203-01")
        self.assertEqual(items[0]["电梯编号"], "TJ-20230002")

        resp = self.client.get("/api/rescue/search", params={"电梯编号": "TJ-99999999"})
        self.assertEqual(resp.json()["total"], 0)

        resp = self.client.get("/api/rescue/search", params={"电梯编号": ""})
        self.assertEqual(resp.status_code, 422)

    # -- 03 凭认领凭据从报修单接续复访 --------------------------------------
    def test_03_create_followup_with_claim_credential(self):
        resp = self.client.post("/api/repairs/3/followups", json={
            "救援报送id": 1,
            "认领凭据": R1_CREDENTIAL,
            "复访说明": "值守员复访被困乘客",
        })
        self.assertEqual(resp.status_code, 200, resp.text)
        receipt = resp.json()["receipt"]
        self.__class__.followup_id = receipt["复访id"]
        self.__class__.receipt_no = receipt["回执号"]
        self.assertEqual(receipt["状态"], "待核对")
        self.assertEqual(receipt["报送编号"], "R1")
        self.assertTrue(receipt["回执号"].startswith("RC-"))

    def test_04_followup_requires_matching_credential_and_elevator(self):
        # 凭据错误：只有搜索结果的旧认领不得发起复访。
        resp = self.client.post("/api/repairs/3/followups", json={
            "救援报送id": 1, "认领凭据": "CLM-FAKE",
        })
        self.assertEqual(resp.status_code, 409)

        # 跨电梯挂接：另一台梯的报送到本报修单，拒绝。
        resp = self.client.post("/api/repairs/3/followups", json={
            "救援报送id": 2, "认领凭据": "CLM-ANY",
        })
        self.assertEqual(resp.status_code, 409)

        # 无上报原件的报送不发凭据。
        self.assertIsNone(claim_credential(SEED_ROWS["rescue_report"][1]))

    def test_05_duplicate_followup_is_idempotent(self):
        resp = self.client.post("/api/repairs/3/followups", json={
            "救援报送id": 1, "认领凭据": R1_CREDENTIAL,
        })
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertIn("幂等", body["message"])
        self.assertEqual(body["receipt"]["回执号"], self.__class__.receipt_no)
        self.assertEqual(body["receipt"]["复访id"], self.__class__.followup_id)

    # -- 06 站点补报 R2：独立编号 + 更正误填派发号并留痕 --------------------
    def test_06_register_r2_corrects_dispatch_number(self):
        resp = self.client.post("/api/rescue/reports", json={
            "事件编号": "EVT-20251203-01",
            "电梯编号": "TJ-20230002",
            "困人时间": "2025-12-03 10:02",
            "到达时间": "2025-12-03 10:14",
            "派发号": "DSP-R1-9001",
            "报送来源": "站点补报",
            "备注": "更正首次上报误填的派发号",
        })
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertEqual(body["report"]["报送编号"], "R2")
        correction = body["派发号更正"]
        self.assertEqual(correction["原派发号"], "DSP-WRONG-7788")
        self.assertEqual(correction["更正后派发号"], "DSP-R1-9001")
        self.assertEqual(correction["依据报送"], "R2")
        self.__class__.r2_id = body["report"]["报送id"]

        # 事件回查：同事故两个报送来源，各自独立编号，更正史可回查。
        event = self.client.get("/api/rescue/events/EVT-20251203-01").json()
        self.assertEqual([s["报送编号"] for s in event["报送来源"]], ["R1", "R2"])
        self.assertEqual(event["权威派发号"], "DSP-R1-9001")
        self.assertEqual(event["派发号更正史"][0]["原派发号"], "DSP-WRONG-7788")

    def test_07_r2_cannot_attach_to_other_elevator(self):
        resp = self.client.post("/api/rescue/reports", json={
            "事件编号": "EVT-20251203-01",
            "电梯编号": "TJ-20230006",
            "困人时间": "2025-12-03 10:02",
        })
        self.assertEqual(resp.status_code, 409)

    def test_08_search_old_number_flags_conflict(self):
        # 旧检索结果里的误填号仍能搜到该事件，但带冲突标记与历史号。
        resp = self.client.get("/api/rescue/search", params={
            "电梯编号": "TJ-20230002", "派发号": "DSP-WRONG-7788",
        })
        self.assertEqual(resp.status_code, 200)
        items = resp.json()["items"]
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0]["派发号冲突"])
        self.assertEqual(items[0]["权威派发号"], "DSP-R1-9001")
        self.assertIn("DSP-WRONG-7788", items[0]["历史派发号"])

        resp = self.client.get("/api/rescue/search", params={
            "电梯编号": "TJ-20230002", "派发号": "DSP-R1-9001",
        })
        self.assertFalse(resp.json()["items"][0]["派发号冲突"])

    # -- 09 同一台梯连续两次报困：独立事件编号 ------------------------------
    def test_09_same_elevator_second_incident_gets_own_event(self):
        resp = self.client.post("/api/rescue/reports", json={
            "电梯编号": "TJ-20230002",
            "困人时间": "2025-12-03 14:20",
            "到达时间": "2025-12-03 14:30",
            "派发号": "DSP-OTHER-0002",
            "报送来源": "再次报困",
        })
        self.assertEqual(resp.status_code, 200)
        report = resp.json()["report"]
        self.assertEqual(report["事件编号"], "EVT-20251203-02")
        self.assertNotEqual(report["事件编号"], "EVT-20251203-01")

        # 全天检索返回两个独立事件，不合并。
        items = self.client.get("/api/rescue/search", params={
            "电梯编号": "TJ-20230002",
            "起始": "2025-12-03 00:00",
            "结束": "2025-12-03 23:59",
        }).json()["items"]
        self.assertEqual({i["事件编号"] for i in items},
                         {"EVT-20251203-01", "EVT-20251203-02"})

    # -- 10 查询不可用：检索 503，报修/补报/复访申请照常 --------------------
    def test_10_outage_blocks_search_but_not_intake(self):
        # 中断前先取得第二事件编号（中断期间检索本身应 503）。
        second_event = self.client.get("/api/rescue/search", params={
            "电梯编号": "TJ-20230002", "派发号": "DSP-OTHER-0002",
        }).json()["items"][0]["事件编号"]

        self.rw._availability["available"] = False
        self.assertEqual(
            self.client.get("/api/rescue/search",
                            params={"电梯编号": "TJ-20230002"}).status_code,
            503,
        )
        self.assertEqual(
            self.client.get("/api/rescue/events/EVT-20251203-01").status_code,
            503,
        )

        # 报修登记仍能受理。
        repair_resp = self.client.post("/api/repair", json={"values": {
            "电梯编号": "TJ-20230002", "故障现象": "查询中断期间报修", "报修人": "值班台",
        }})
        self.assertTrue(repair_resp.json()["ok"])

        # 站点补报仍能受理，且不等待本单。
        r2_resp = self.client.post("/api/rescue/reports", json={
            "事件编号": second_event,
            "电梯编号": "TJ-20230002",
            "困人时间": "2025-12-03 14:20",
            "派发号": "DSP-OTHER-0002",
            "报送来源": "站点补报",
        })
        self.assertEqual(r2_resp.status_code, 200)

        # 复访申请受理不依赖查询服务：用 R1 的有效凭据仍可在中断期间提交。
        followup_resp = self.client.post("/api/repairs/3/followups", json={
            "救援报送id": 1, "认领凭据": R1_CREDENTIAL,
        })
        self.assertEqual(followup_resp.status_code, 200)
        self.assertIn("幂等", followup_resp.json()["message"])
        self.rw._availability["available"] = True

    # -- 11 复访确认：材料裁决 ----------------------------------------------
    def test_11_confirm_requires_authoritative_material(self):
        fid = self.__class__.followup_id

        # 只凭误填旧号挂接：拒绝，且不能把 R2（另一报送来源）挂进本单。
        bad = self.client.post(f"/api/followups/{fid}/confirm", json={
            "原派发材料": {
                "派发号": "DSP-WRONG-7788",
                "电梯编号": "TJ-20230002",
                "困人时间": "2025-12-03 10:02",
                "派往救援": "R2",
            }
        })
        self.assertEqual(bad.status_code, 409)
        self.assertIn("R1", bad.json()["detail"])

        # 设备不符、时间不符同样拒绝。
        for material in (
            {"派发号": "DSP-R1-9001", "电梯编号": "TJ-20230006",
             "困人时间": "2025-12-03 10:02", "派往救援": "R1"},
            {"派发号": "DSP-R1-9001", "电梯编号": "TJ-20230002",
             "困人时间": "2025-12-03 14:20", "派往救援": "R1"},
        ):
            self.assertEqual(
                self.client.post(f"/api/followups/{fid}/confirm",
                                 json={"原派发材料": material}).status_code,
                409,
            )
        # 被拒后申请仍保留待核对（不终结），最近一次拒绝的材料留痕，可补正后再确认。
        entry = self.client.get(f"/api/followup/{fid}").json()
        self.assertEqual(entry["status"], "待核对")
        self.assertTrue(entry["abnormal"])
        self.assertEqual(entry["确认材料"]["派发号"], "DSP-R1-9001")
        self.assertEqual(entry["确认材料"]["派往救援"], "R1")

    def test_12_confirm_with_valid_material_links_repair(self):
        fid = self.__class__.followup_id
        ok = self.client.post(f"/api/followups/{fid}/confirm", json={
            "原派发材料": {
                "派发号": "DSP-R1-9001",
                "电梯编号": "TJ-20230002",
                "困人时间": "2025-12-03 10:02",
                "派往救援": "R1",
            }
        })
        self.assertEqual(ok.status_code, 200, ok.text)
        receipt = ok.json()["receipt"]
        self.assertEqual(receipt["状态"], "已确认")
        self.assertEqual(receipt["受理次数"], 1)

        # 报修单重新打开时可核对实际受理的救援来源与原派发号。
        repair = self.client.get("/api/repair/3").json()
        self.assertEqual(repair["关联救援"]["报送编号"], "R1")
        self.assertEqual(repair["关联救援"]["原派发号"], "DSP-R1-9001")
        self.assertEqual(repair["关联救援"]["事件编号"], "EVT-20251203-01")
        self.assertEqual(repair["关联救援"]["回执号"], self.__class__.receipt_no)

        # 重复确认不再受理，受理次数不增加。
        again = self.client.post(f"/api/followups/{fid}/confirm", json={})
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.json()["receipt"]["受理次数"], 1)

    # -- 13 无材料 + 查询不可用：保留挂起，恢复后可确认 ---------------------
    def test_13_outage_holds_application_then_confirms(self):
        # 为避免与已确认申请冲突，另登记一张报修单，接续第二事件的首次报送 R3。
        repair_resp = self.client.post("/api/repair", json={"values": {
            "电梯编号": "TJ-20230002", "故障现象": "下午再次困人的复访接续", "报修人": "值班台",
        }})
        new_repair_id = repair_resp.json()["entry"]["id"]
        report3 = self.client.get("/api/rescue_report/3").json()
        cred3 = claim_credential(report3)
        created = self.client.post(f"/api/repairs/{new_repair_id}/followups", json={
            "救援报送id": 3, "认领凭据": cred3,
        })
        self.assertEqual(created.status_code, 200, created.text)
        fid2 = created.json()["receipt"]["复访id"]

        # 无材料且查询不可用：保留挂起，不确认、不挂接。
        self.rw._availability["available"] = False
        held = self.client.post(f"/api/followups/{fid2}/confirm", json={})
        self.assertEqual(held.status_code, 200)
        self.assertEqual(held.json()["receipt"]["状态"], "已挂起")
        self.assertNotIn("关联救援",
                         self.client.get(f"/api/repair/{new_repair_id}").json())

        # 恢复后凭原派发材料确认（材料按第二事件自己的派发号与报送编号核对）。
        self.rw._availability["available"] = True
        ok = self.client.post(f"/api/followups/{fid2}/confirm", json={
            "原派发材料": {
                "派发号": report3["派发号"],
                "电梯编号": "TJ-20230002",
                "困人时间": report3["困人时间"],
                "派往救援": report3["报送编号"],
            }
        })
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual(ok.json()["receipt"]["状态"], "已确认")

        # 查询可用但无材料仍不能确认：另起一份待核对申请验证。
        repair_resp2 = self.client.post("/api/repair", json={"values": {
            "电梯编号": "TJ-20230002", "故障现象": "无材料确认的负向校验", "报修人": "值班台",
        }})
        repair_id2 = repair_resp2.json()["entry"]["id"]
        created2 = self.client.post(f"/api/repairs/{repair_id2}/followups", json={
            "救援报送id": 3, "认领凭据": cred3,
        })
        fid3 = created2.json()["receipt"]["复访id"]
        no_material = self.client.post(f"/api/followups/{fid3}/confirm", json={})
        self.assertEqual(no_material.status_code, 409)
        self.assertIn("原派发材料", no_material.json()["detail"])

    # -- 14 回执重送：回查实际救援与原派发号，幂等 --------------------------
    def test_14_replay_is_idempotent_and_traceable(self):
        fid = self.__class__.followup_id
        first = self.client.post(f"/api/followups/{fid}/replay").json()["receipt"]
        second = self.client.post(f"/api/followups/{fid}/replay").json()["receipt"]
        self.assertEqual(first, second)
        self.assertEqual(first["实际采用救援"], "R1")
        self.assertEqual(first["实际事件编号"], "EVT-20251203-01")
        self.assertEqual(first["原派发号"], "DSP-R1-9001")
        self.assertEqual(first["认领时派发号"], "DSP-WRONG-7788")
        self.assertTrue(first["可派出"])
        self.assertEqual(first["受理次数"], 1)

    # -- 15 只有搜索结果、没有上报原件的旧认领：不得派出 --------------------
    def test_15_legacy_search_only_claim_rejected(self):
        legacy = self.client.get("/api/followup/1").json()
        self.assertFalse(legacy["含上报原件"])
        self.assertEqual(
            self.client.post("/api/followups/1/confirm", json={}).status_code, 409)
        self.assertEqual(
            self.client.post("/api/followups/1/replay").status_code, 409)

    # -- 16 可用性开关 ------------------------------------------------------
    def test_16_availability_toggle(self):
        self.assertTrue(self.client.get("/api/rescue/availability").json()["available"])
        self.client.post("/api/rescue/availability", json={"available": False})
        self.assertFalse(self.client.get("/api/rescue/availability").json()["available"])
        self.assertEqual(
            self.client.get("/api/rescue/search",
                            params={"电梯编号": "TJ-20230002"}).status_code,
            503,
        )
        self.client.post("/api/rescue/availability", json={"available": True})


if __name__ == "__main__":
    unittest.main()
