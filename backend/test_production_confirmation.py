import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import auth
import production_confirmation as pc


class ProductionConfirmationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = pc.ConfirmationStore(os.path.join(self.tmp.name, "confirm.db"))
        self.task = {"id": "task-1", "customer": "客户", "params": {
            "zmls": "长拉手", "fmls": "背包拉手", "sel_hys": "可拆卸合页", "lock_core_height": 1150,
            "mshd": 80, "panel_mode": "H型布局"}}
        self.repo = type("Repo", (), {"get_task": lambda _, key: self.task if key == "task-1" else None})()
        for name, value in (("store", self.store), ("task_repository", self.repo)):
            p = patch.object(pc, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.app = FastAPI()
        self.app.include_router(pc.router)
        self.user = {"uid": "A", "role": "录入员"}
        self.app.dependency_overrides[auth.get_current_user] = lambda: self.user
        self.client = TestClient(self.app)
        self.url = "/api/production-confirmations/task-1"

    def test_seed_save_reload_and_independence(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["cache-control"])
        draft = response.json()["document"]
        self.assertEqual(draft["version"], 0)
        data = draft["data"]
        self.assertEqual(data["front_handle"]["style"], "长拉手")
        self.assertEqual(data["lock_core_height"], 1150)
        self.assertEqual(data["front"]["composition"], "大板")
        self.assertEqual(data["front"]["thickness"], "")
        self.assertEqual(data["trim"]["surface"], "直丝")
        data["back"]["composition"] = "三板拼接"
        data["reinforcement"] = "锁位加强板"
        result = self.client.put(self.url, json={"version": 0, "data": data})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["document"]["version"], 1)
        self.task["params"]["zmls"] = "改了主表单"
        self.assertEqual(self.client.get(self.url).json()["document"]["data"], data)
        self.assertNotIn("production_confirmation", self.task)
        restarted = pc.ConfirmationStore(self.store.path)
        self.assertEqual(restarted.get("task-1")["data"], data)
        with restarted.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0], 1)

    def test_revision_conflict_and_review(self):
        draft = self.client.get(self.url).json()
        payload = {"version": 0, "source_revision": draft["source_revision"], "data": {"notes": "保留"}}
        self.assertEqual(self.client.put(self.url, json=payload).status_code, 200)
        self.assertEqual(self.client.get(self.url).json()["source_status"], "current")
        self.task["params"]["dw"] = 1600
        changed = self.client.get(self.url).json()
        self.assertEqual(changed["source_status"], "changed")
        self.assertEqual(changed["document"]["data"]["notes"], "保留")
        payload["version"] = 1
        self.assertEqual(self.client.put(self.url, json=payload).status_code, 409)
        payload["source_revision"] = changed["source_revision"]
        self.assertEqual(self.client.put(self.url, json=payload).status_code, 200)
        self.assertEqual(self.client.get(self.url).json()["source_status"], "current")

    def test_only_exact_a_can_read_or_write(self):
        for uid, role in (("B", "录入员"), ("a", "录入员"), ("root", "超级管理员")):
            self.user = {"uid": uid, "role": role, "name": "销售小A"}
            self.assertEqual(self.client.get(self.url).status_code, 403)
            self.assertEqual(self.client.put(self.url, json={"version": 0, "data": {}}).status_code, 403)
        self.assertIsNone(self.store.get("task-1"))
        self.app.dependency_overrides.clear()
        self.assertEqual(self.client.get(self.url).status_code, 401)
        self.assertEqual(self.client.put(self.url, json={"version": 0, "data": {}}).status_code, 401)

    def test_missing_source_and_validation(self):
        self.assertEqual(self.client.get("/api/production-confirmations/missing").status_code, 404)
        self.assertEqual(self.client.put("/api/production-confirmations/missing", json={"version":0,"data":{}}).status_code, 404)
        for data in ({"lock_core_height": 0}, {"front": {"surface":"invalid"}},
                     {"notes":"x"*4001}, {"unexpected":True}):
            self.assertEqual(self.client.put(self.url, json={"version":0,"data":data}).status_code, 422)

    def test_stale_and_concurrent_writes_do_not_overwrite(self):
        def save(_):
            try:
                return self.store.save("task-1", pc.SaveConfirmation(version=0, data=pc.ProductionDetails()), "A")["version"]
            except HTTPException as exc:
                return exc.status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(save, range(2)))
        self.assertCountEqual(results, [1,409])
        before = self.store.get("task-1")
        stale = self.client.put(self.url, json={"version":0,"data":{"notes":"stale"}})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(self.store.get("task-1"), before)
        self.assertEqual(self.client.put(self.url, json={"version":1,"data":{"notes":"new"}}).status_code, 200)


if __name__ == "__main__":
    unittest.main()
