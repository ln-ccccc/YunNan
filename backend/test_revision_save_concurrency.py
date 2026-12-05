"""保存 / 回滚的并发与故障注入回归（真实线程；同一批用例既跑 SQLite 也跑真实 MySQL）。

- 默认：本用例自建的临时文件 SQLite（WAL）。内存库每个连接各是一个空库，没法并发。
- 设置了 YUNNAN_TEST_DATABASE_URI 时（见 conftest.py）：在真实 MySQL 上重跑。行锁、
  FOR UPDATE、大小写不敏感排序规则下的内容 CAS 都是数据库的真实行为，以这一轮为准。

只使用一次性测试库，不接触生产库或验收库 yunnan_r02。断言的共同口径：
1. 并发时恰好一个请求成功，另一个 409，正式内容与成功方完全一致（不是两方的混合）；
2. 修订行、快照文件、统计 sidecar、审计记录四者指向同一个修订号和同一份内容；
3. 任何失败路径都不留下修订、审计、sidecar、写了一半的临时文件。
"""
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from shapely.geometry import shape
from sqlalchemy import event, text

import test_classification_result_api as fixtures
from applications import create_app
from applications.configs import config
from applications.extensions import db
from applications.models.classification_result import ClassificationEditAudit, ClassificationResult, ClassificationRevision
from applications.project_hub import classification_results as service
from applications.project_hub import classification_stats
from applications.project_hub.classification_stats import _revision_stats_path, resolve_result_stats

EXTERNAL_URI = os.environ.get("YUNNAN_TEST_DATABASE_URI", "").strip()
ON_MYSQL = EXTERNAL_URI.startswith("mysql")


def _signatures(collection):
    """按编号整理成 {编号: (地类, 几何)}：服务端规范化后的快照属性更多，比较时只看业务内容。"""
    return {
        feature["properties"]["feature_id"]: (feature["properties"]["class_code"], shape(feature["geometry"]))
        for feature in collection["features"]
    }


class ConcurrentApiTestCase(unittest.TestCase):
    ROI = fixtures.TestClassificationResultAPI.ROI
    _create_project_resources = fixtures.TestClassificationResultAPI._create_project_resources
    _create_ready_result = fixtures.TestClassificationResultAPI._create_ready_result
    _editable_feature_collection = fixtures.TestClassificationResultAPI._editable_feature_collection

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self._patches = []
        if not EXTERNAL_URI:
            self._patch(config["testing"], "SQLALCHEMY_DATABASE_URI", "sqlite:///" + str(self.root / "concurrent.sqlite"))
            self._patch(
                config["testing"], "SQLALCHEMY_ENGINE_OPTIONS",
                {"connect_args": {"check_same_thread": False, "timeout": 30}},
            )
        self.previous_storage_root = os.environ.get("PROJECT_STORAGE_ROOT")
        os.environ["PROJECT_STORAGE_ROOT"] = str(self.root / "project_storage")
        self.app = create_app("testing")
        self.ctx = self.app.app_context()
        self.ctx.push()
        if not EXTERNAL_URI:
            # 回滚日志模式下，等写锁的连接自己握着读锁，会挡住对方提交（互等超时）。WAL 没有这个问题。
            with db.engine.connect() as connection:
                connection.execute(text("PRAGMA journal_mode=WAL"))
        db.create_all()
        self.client = self.app.test_client()
        with self.client.session_transaction() as session:
            session["admin_user_id"] = 1
        self.project_id, self.mine_resource, self.basemap_resource = self._create_project_resources()
        self.result = self._create_ready_result()
        self.result_id = self.result.id

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        db.engine.dispose()
        self.ctx.pop()
        for item in reversed(self._patches):
            item.stop()
        if self.previous_storage_root is None:
            os.environ.pop("PROJECT_STORAGE_ROOT", None)
        else:
            os.environ["PROJECT_STORAGE_ROOT"] = self.previous_storage_root
        self.temp_dir.cleanup()

    def _patch(self, target, name, value):
        item = patch.object(target, name, value)
        item.start()
        self._patches.append(item)

    # ---- 夹具 ----
    def _result_url(self, suffix=""):
        return f"/api/projects/{self.project_id}/classification-results/{self.result_id}{suffix}"

    def _revisions_dir(self):
        return (
            Path(os.environ["PROJECT_STORAGE_ROOT"]) / "projects" / str(self.project_id)
            / "outputs" / "classification-results" / str(self.result_id) / "revisions"
        )

    def _revision_snapshot_path(self, revision_no):
        return self._revisions_dir() / f"{revision_no}.geojson"

    def _feature(self, class_code=0):
        """自动基线里那个面的受限编辑表示（编号沿用），可指定新地类。"""
        feature = self._editable_feature_collection()["features"][0]
        feature["properties"]["class_code"] = class_code
        return feature

    @staticmethod
    def _extra_feature(class_code=2, feature_id="client-extra", origin=(6.0, 6.0)):
        x, y = origin
        square = {"type": "Polygon", "coordinates": [[[x, y], [x + 3, y], [x + 3, y + 3], [x, y + 3], [x, y]]]}
        return {"type": "Feature", "properties": {"class_code": class_code, "feature_id": feature_id}, "geometry": square}

    @staticmethod
    def _body(base, features):
        return {"base_revision_no": base, "feature_collection": {"type": "FeatureCollection", "features": features}}

    @classmethod
    def _checked(cls, base, features):
        return {**cls._body(base, features), "confirm_new_overlap": False}

    def _save(self, base, features, *, expected=200, suffix="/revisions"):
        body = self._body(base, features)
        if not features:
            body["confirm_empty"] = True  # 清空成果需要显式确认（既有规则）
        response = self.client.post(self._result_url(suffix), json=body)
        self.assertEqual(response.status_code, expected, response.data)
        return response

    def _preview(self, base, target, *, expected=200):
        response = self.client.post(
            self._result_url("/revisions/rollback-preview"), json={"base_revision_no": base, "target_revision_no": target},
        )
        self.assertEqual(response.status_code, expected, response.data)
        return response.get_json()["data"] if expected == 200 else response

    @staticmethod
    def _rollback_body(base, target, preview):
        return {"base_revision_no": base, "target_revision_no": target, "confirm": True, "fingerprint": preview["fingerprint"]}

    def _rollback(self, base, target, preview, *, expected=200):
        response = self.client.post(self._result_url("/revisions/rollback"), json=self._rollback_body(base, target, preview))
        self.assertEqual(response.status_code, expected, response.data)
        return response

    def _state(self):
        """最新已提交的状态。

        先结束主线程会话里的读事务再读：MySQL 默认 REPEATABLE READ，事务里第一条查询就定了读视图，
        线程提交之后沿用旧事务读到的仍是旧快照（会误报「版本号没前进」）。
        """
        db.session.rollback()
        db.session.expire_all()
        row = ClassificationResult.query.filter_by(id=self.result_id).first()
        revisions = ClassificationRevision.query.filter_by(result_id=self.result_id).order_by(ClassificationRevision.revision_no).all()
        audits = ClassificationEditAudit.query.filter_by(result_id=self.result_id).order_by(ClassificationEditAudit.id).all()
        return {
            "current_revision_no": row.current_revision_no,
            "current": json.loads(row.current_feature_collection_json),
            "revisions": {item.revision_no: (item.source, json.loads(item.feature_collection_json)) for item in revisions},
            "audits": [(item.revision_no, item.action, json.loads(item.details_json)) for item in audits],
        }

    def _files(self):
        """修订目录里除自动版本 sidecar（发布时写下的 0.stats.json）以外的文件：快照、sidecar、临时文件都在内。"""
        directory = self._revisions_dir()
        return sorted(path.name for path in directory.iterdir() if path.name != "0.stats.json") if directory.exists() else []

    def _assert_same_features(self, actual, expected):
        left, right = _signatures(actual), _signatures(expected)
        self.assertEqual(sorted(left), sorted(right))
        for feature_id, (class_code, geometry) in right.items():
            self.assertEqual(left[feature_id][0], class_code, feature_id)
            self.assertTrue(left[feature_id][1].equals(geometry), feature_id)

    def _assert_files_match_revision(self, state, revision_no):
        """快照文件、sidecar 与数据库里这个修订号的内容一致。"""
        source, snapshot = state["revisions"][revision_no]
        stored = json.loads(self._revision_snapshot_path(revision_no).read_text(encoding="utf-8"))
        self._assert_same_features(stored, snapshot)
        sidecar = json.loads(_revision_stats_path(self.project_id, self.result_id, revision_no).read_text(encoding="utf-8"))
        self.assertEqual(sidecar["revision_no"], revision_no)
        self.assertEqual(sidecar["feature_count"], len(snapshot["features"]))
        return source, snapshot

    def _run_together(self, calls):
        """多个请求各占一个线程、同一条起跑线同时发出。calls: [(后缀, 请求体)]，返回各自的 (状态码, JSON)。"""
        barrier = threading.Barrier(len(calls))
        outcomes = [None] * len(calls)

        def worker(index, suffix, body):
            try:
                with self.app.app_context():
                    client = self.app.test_client()
                    with client.session_transaction() as session:
                        session["admin_user_id"] = 1
                    barrier.wait(10)
                    response = client.post(self._result_url(suffix), json=body)
                    outcomes[index] = (response.status_code, response.get_json())
            except Exception as error:  # noqa: BLE001 - 线程里的异常要带回主线程才算失败
                outcomes[index] = ("EXC", repr(error))

        threads = [threading.Thread(target=worker, args=(index, suffix, body)) for index, (suffix, body) in enumerate(calls)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertTrue(all(item is not None for item in outcomes), outcomes)
        self.assertFalse(any(item[0] == "EXC" for item in outcomes), outcomes)
        return outcomes


class TestConcurrentWriters(ConcurrentApiTestCase):
    def test_two_users_saving_together_commit_only_one_version(self):
        """两个用户基于同一版本各改一次地类同时提交（一个走受检保存、一个走旧接口）：只能有一份成为正式版本。"""
        bodies = [self._checked(0, [self._feature(class_code=2)]), self._body(0, [self._feature(class_code=3)])]
        outcomes = self._run_together([("/revisions/checked", bodies[0]), ("/revisions", bodies[1])])

        self.assertEqual(sorted(item[0] for item in outcomes), [200, 409], outcomes)
        winner = next(item[1]["data"]["feature_collection"] for item in outcomes if item[0] == 200)  # 以服务端规范化后的为准
        state = self._state()
        self.assertEqual(state["current_revision_no"], 1)
        self._assert_same_features(state["current"], winner)
        self.assertEqual(state["revisions"][1][1], state["current"])
        self.assertEqual([(row[0], row[1]) for row in state["audits"] if row[0] == 1], [(1, "manual_save")])
        self.assertEqual(self._files(), ["1.geojson", "1.stats.json"])
        self._assert_files_match_revision(state, 1)
        loser = next(item[1] for item in outcomes if item[0] == 409)
        self.assertEqual(loser["msg"], "成果已被其他保存更新")
        self.assertEqual(loser["data"]["details"]["base_revision_no"], 0)
        self.assertEqual(loser["data"]["details"]["current_revision_no"], 1)

    def test_saving_and_rolling_back_together_never_silently_overwrites(self):
        """普通保存与回滚同时基于 V1 提交：正式版本只能是二者之一完整的内容。"""
        self._save(0, [self._feature(class_code=2), self._extra_feature(class_code=2)])  # V1：改类 + 新增一个面
        preview = self._preview(1, 0)
        edit = self._checked(1, [self._feature(class_code=3), self._extra_feature(class_code=4)])
        outcomes = self._run_together([("/revisions/rollback", self._rollback_body(1, 0, preview)), ("/revisions/checked", edit)])

        self.assertEqual(sorted(item[0] for item in outcomes), [200, 409], outcomes)
        rollback_won = outcomes[0][0] == 200
        state = self._state()
        self.assertEqual(state["current_revision_no"], 2)
        self.assertEqual(len(state["revisions"]), 3)
        if rollback_won:
            # 回滚赢了：恢复成 V0 的内容——新增的面没有了，原面回到地类 0、编号不变
            self._assert_same_features(state["current"], state["revisions"][0][1])
            self.assertEqual(state["revisions"][2][0], "rollback")
            self.assertEqual([(row[1], row[2].get("target_revision_no")) for row in state["audits"] if row[0] == 2], [("rollback", 0)])
        else:
            self._assert_same_features(state["current"], outcomes[1][1]["data"]["feature_collection"])
            self.assertEqual(state["revisions"][2][0], "manual")
            self.assertEqual([row[1] for row in state["audits"] if row[0] == 2], ["manual_save"])
        self.assertEqual(self._files(), ["1.geojson", "1.stats.json", "2.geojson", "2.stats.json"])
        self._assert_files_match_revision(state, 2)

    def test_two_rollbacks_together_create_exactly_one_correct_revision(self):
        """两个人同时把 V2 回滚到不同目标：新修订只能完整等于其中一个目标，快照与审计对得上，历史不动。"""
        self._save(0, [self._feature(class_code=2), self._extra_feature(class_code=2)])  # V1
        self._save(1, [self._feature(class_code=3)])  # V2
        bodies = [self._rollback_body(2, 0, self._preview(2, 0)), self._rollback_body(2, 1, self._preview(2, 1))]
        outcomes = self._run_together([("/revisions/rollback", bodies[0]), ("/revisions/rollback", bodies[1])])

        self.assertEqual(sorted(item[0] for item in outcomes), [200, 409], outcomes)
        target = 0 if outcomes[0][0] == 200 else 1
        state = self._state()
        self.assertEqual(state["current_revision_no"], 3)
        self.assertEqual(len(state["revisions"]), 4)
        self._assert_same_features(state["current"], state["revisions"][target][1])
        self.assertEqual(state["revisions"][3][0], "rollback")
        self.assertEqual([(row[1], row[2].get("target_revision_no")) for row in state["audits"] if row[0] == 3], [("rollback", target)])
        self.assertEqual(self._files(), ["1.geojson", "1.stats.json", "2.geojson", "2.stats.json", "3.geojson", "3.stats.json"])
        self._assert_files_match_revision(state, 3)
        # 没被选中的历史版本原样保留
        self.assertEqual([feature["properties"]["class_code"] for feature in state["revisions"][2][1]["features"]], [3])
        self.assertEqual(len(state["revisions"][1][1]["features"]), 2)


class TestContentCompareAndSet(ConcurrentApiTestCase):
    """版本号没变、内容变了：回滚必须拒绝；失败方的清理不得碰到成功方的文件。"""

    def _rollback_while_row_changes_between_preview_and_claim(self, mutate):
        """预览已过、条件更新未到的那一瞬，成果行被别处改动。mutate 拿到一个独立已提交的连接。"""
        self._save(0, [self._feature(class_code=2)])  # V1
        preview = self._preview(1, 0)
        before = (self._state(), self._files())
        real_validate = service._validate_save_payload
        calls = {"count": 0}

        def validate_then_touch(*args, **kwargs):
            result = real_validate(*args, **kwargs)
            calls["count"] += 1
            if calls["count"] == 2:  # 第 1 次在提交前重新预览里，第 2 次在正式保存里
                with db.engine.begin() as connection:
                    mutate(connection)
            return result

        with patch.object(service, "_validate_save_payload", validate_then_touch):
            response = self.client.post(self._result_url("/revisions/rollback"), json=self._rollback_body(1, 0, preview))
        self.assertEqual(calls["count"], 2)
        return response, before

    def test_same_revision_with_different_content_is_rejected(self):
        def change_case_only(connection):
            # 只改大小写：库的排序规则大小写不敏感，逐字的内容 CAS 必须仍然认出内容变了
            current = connection.execute(
                text("SELECT current_feature_collection_json FROM classification_results WHERE id=:id"), {"id": self.result_id},
            ).scalar()
            changed = current.replace("building", "Building")
            self.assertNotEqual(changed, current)
            self.assertEqual(changed.lower(), current.lower())
            connection.execute(
                text("UPDATE classification_results SET current_feature_collection_json=:value WHERE id=:id"),
                {"value": changed, "id": self.result_id},
            )

        response, (before_state, before_files) = self._rollback_while_row_changes_between_preview_and_claim(change_case_only)
        self.assertEqual(response.status_code, 422, response.data)
        self.assertEqual(response.get_json()["data"]["details"]["code"], "ROLLBACK_CONFIRMATION_STALE")
        self.assertEqual(response.get_json()["data"]["details"]["current_revision_no"], 1)
        after = self._state()
        self.assertEqual(after["current_revision_no"], before_state["current_revision_no"])
        self.assertEqual(after["revisions"], before_state["revisions"])  # 没有生成修订
        self.assertEqual(after["audits"], before_state["audits"])  # 没有审计
        self.assertEqual(self._files(), before_files)  # 没有快照、sidecar、临时文件
        # 当前行仍是被改过的那份内容（改动者的结果原样留着），回滚没有碰它

    def test_revision_advanced_meanwhile_is_reported_as_conflict_not_content_change(self):
        other_snapshot = json.dumps(self._state()["current"], ensure_ascii=False)  # 另一个用户保存出的 V2

        def other_user_saves_next_version(connection):
            connection.execute(text("UPDATE classification_results SET current_revision_no=2 WHERE id=:id"), {"id": self.result_id})
            connection.execute(
                text("INSERT INTO classification_revisions (result_id, revision_no, source, author, feature_count, snapshot_path, feature_collection_json, create_time) "
                     "VALUES (:id, 2, 'manual', 'someone', 1, 'test', :snapshot, CURRENT_TIMESTAMP)"),
                {"id": self.result_id, "snapshot": other_snapshot},
            )

        response, (before_state, _before_files) = self._rollback_while_row_changes_between_preview_and_claim(other_user_saves_next_version)
        self.assertEqual(response.status_code, 409, response.data)
        self.assertEqual(response.get_json()["msg"], "成果已被其他保存更新")
        self.assertEqual(response.get_json()["data"]["details"]["current_revision_no"], 2)
        # 回滚没有落库：没有 V3、没有回滚审计、没有它的快照
        state = self._state()
        self.assertNotIn(3, state["revisions"])
        self.assertFalse(any(row[1] == "rollback" for row in state["audits"]))
        self.assertNotIn("3.geojson", self._files())
        self.assertEqual(len(before_state["revisions"]), 2)

    def test_cleanup_of_failed_save_cannot_delete_files_of_inflight_winner(self):
        self._race_failed_writer_against_inflight_winner(
            failed_call=("/revisions", self._body(0, [self._feature(class_code=2)])),
            winner_call=("/revisions", self._body(0, [self._feature(class_code=3)])),
        )

    def test_cleanup_of_failed_rollback_cannot_delete_files_of_inflight_save(self):
        self._save(0, [self._feature(class_code=2)])  # V1
        self._race_failed_writer_against_inflight_winner(
            failed_call=("/revisions/rollback", self._rollback_body(1, 0, self._preview(1, 0))),
            winner_call=("/revisions", self._body(1, [self._feature(class_code=3)])),
        )

    def _race_failed_writer_against_inflight_winner(self, *, failed_call, winner_call):
        """失败方的清理撞上「成功方已把快照转正、还没提交」的窗口：成功方的文件一个都不能少。

        时序由钩子钉死：
          失败方条件更新成功（持有行锁） → 成功方发出条件更新（在行锁上排队） → 失败方提交失败并回滚
          → 成功方拿到行锁、写 sidecar、转正快照（未提交） → 失败方开始清理（必须等行锁）
          → 成功方提交 → 失败方的清理这时才看到修订行，保留文件并报 409。
        在真实 MySQL 上断言的就是这个顺序；SQLite 上成功方与清理方谁先拿到写锁由调度决定，
        但两种顺序的最终结果都必须是「成功方的修订完整」。
        """
        events = []
        threads = {}
        failed_cas_done = threading.Event()
        winner_cas_issued = threading.Event()
        settle_lock_attempt = threading.Event()
        real_commit = db.session.commit
        real_replace = service.os.replace
        outcomes = {}

        def before_cursor_execute(connection, cursor, statement, parameters, context, executemany):
            current = threading.current_thread()
            if statement.startswith("UPDATE classification_results") and "current_revision_no" in statement:
                if current is threads.get("failed"):
                    failed_cas_done.set()
                elif current is threads.get("winner"):
                    events.append("成功方发出条件更新（排队等行锁）")
                    winner_cas_issued.set()
            elif "SET id=id" in statement:
                events.append("失败方开始清理（申请行锁）")
                settle_lock_attempt.set()

        def commit_of_failed_writer_raises():
            if threading.current_thread() is threads.get("failed"):
                self.assertTrue(winner_cas_issued.wait(10), "成功方未在 10 秒内发出条件更新")
                raise RuntimeError("模拟提交失败：连接在应答途中断开")
            real_commit()
            if threading.current_thread() is threads.get("winner"):
                events.append("成功方已提交")

        def replace_then_wait_for_cleanup(source, destination):
            real_replace(source, destination)
            if threading.current_thread() is threads.get("winner"):
                events.append("成功方快照已转正（尚未提交）")
                self.assertTrue(settle_lock_attempt.wait(10), "失败方未在 10 秒内开始清理")

        def run(name, suffix, body):
            try:
                with self.app.app_context():
                    client = self.app.test_client()
                    with client.session_transaction() as session:
                        session["admin_user_id"] = 1
                    response = client.post(self._result_url(suffix), json=body)
                    outcomes[name] = (response.status_code, response.get_json())
            except Exception as error:  # noqa: BLE001
                outcomes[name] = ("EXC", repr(error))

        threads["failed"] = threading.Thread(target=run, args=("failed", *failed_call))
        threads["winner"] = threading.Thread(target=run, args=("winner", *winner_call))
        event.listen(db.engine, "before_cursor_execute", before_cursor_execute)
        try:
            with patch.object(db.session, "commit", commit_of_failed_writer_raises), patch.object(service.os, "replace", replace_then_wait_for_cleanup):
                threads["failed"].start()
                self.assertTrue(failed_cas_done.wait(10), "失败方未在 10 秒内完成条件更新")
                threads["winner"].start()
                for name in ("failed", "winner"):
                    threads[name].join(60)
        finally:
            event.remove(db.engine, "before_cursor_execute", before_cursor_execute)
        self.assertEqual(outcomes["failed"][0], 409, outcomes)
        self.assertEqual(outcomes["winner"][0], 200, outcomes)
        revision = winner_call[1]["base_revision_no"] + 1  # 两方抢的是同一个修订号
        state = self._state()
        self.assertEqual(state["current_revision_no"], revision)
        winner_class = winner_call[1]["feature_collection"]["features"][0]["properties"]["class_code"]
        self.assertEqual([feature["properties"]["class_code"] for feature in state["current"]["features"]], [winner_class])
        self._assert_files_match_revision(state, revision)
        self.assertEqual(self._files(), sorted(f"{number}.{suffix}" for number in range(1, revision + 1) for suffix in ("geojson", "stats.json")))
        # 成功方的人工保存审计在；失败方（回滚时）没有留下审计
        self.assertEqual([row[1] for row in state["audits"] if row[0] == revision], ["manual_save"])
        if ON_MYSQL:
            order = [events.index(name) for name in ("成功方快照已转正（尚未提交）", "失败方开始清理（申请行锁）", "成功方已提交")]
            self.assertEqual(order, sorted(order), events)


class TestFaultInjection(ConcurrentApiTestCase):
    def test_snapshot_file_running_out_of_disk_changes_nothing(self):
        before_state = self._state()

        def write_half_then_fail(path, data, *args, **kwargs):
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(data[: len(data) // 2])
            raise OSError(28, "模拟磁盘已满")

        with patch.object(Path, "write_text", write_half_then_fail):
            response = self._save(0, [self._feature(class_code=2)], expected=500)
        self.assertIn("暂时不可用", response.get_json()["msg"])
        self.assertEqual(self._state(), before_state)
        self.assertEqual(self._files(), [])  # 没有快照、sidecar，也没有写了一半的临时文件

    def test_target_snapshot_corrupted_after_preview_is_rejected_at_commit(self):
        self._save(0, [])  # V1：清空
        preview = self._preview(1, 0)
        before_state = self._state()
        revision = ClassificationRevision.query.filter_by(result_id=self.result_id, revision_no=0).first()
        (Path(os.environ["PROJECT_STORAGE_ROOT"]) / revision.snapshot_path).write_text("{}", encoding="utf-8")
        response = self._rollback(1, 0, preview, expected=422)
        self.assertEqual(response.get_json()["data"]["details"]["code"], "INVALID_REVISION_SNAPSHOT")
        self.assertEqual(self._state(), before_state)
        self.assertEqual(self._files(), ["1.geojson", "1.stats.json"])

    def _rewrite_revision_zero(self, mutate):
        """把 V0 的快照文件与数据库副本一起改掉（文件与库对账能通过），再看后面的校验拦不拦得住。"""
        revision = ClassificationRevision.query.filter_by(result_id=self.result_id, revision_no=0).first()
        snapshot = json.loads(revision.feature_collection_json)
        mutate(snapshot)
        revision.feature_collection_json = json.dumps(snapshot, ensure_ascii=False)
        db.session.commit()
        (Path(os.environ["PROJECT_STORAGE_ROOT"]) / revision.snapshot_path).write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
        return revision, snapshot

    def _restore_revision_zero(self):
        revision = ClassificationRevision.query.filter_by(result_id=self.result_id, revision_no=0).first()
        original = ClassificationResult.query.filter_by(id=self.result_id).first().auto_feature_collection_json
        revision.feature_collection_json = original
        db.session.commit()
        (Path(os.environ["PROJECT_STORAGE_ROOT"]) / revision.snapshot_path).write_text(original, encoding="utf-8")

    def test_rollback_still_validates_target_geometry_roi_and_identity(self):
        self._save(0, [])  # V1：清空，之后尝试回滚到被改坏的 V0
        before_state = self._state()

        def move_outside(snapshot):
            ring = snapshot["features"][0]["geometry"]["coordinates"][0]
            snapshot["features"][0]["geometry"]["coordinates"][0] = [[x + 100.0, y] for x, y in ring]

        def bowtie(snapshot):
            snapshot["features"][0]["geometry"]["coordinates"][0] = [[0.0, 0.0], [4.0, 4.0], [0.0, 4.0], [4.0, 0.0], [0.0, 0.0]]

        def duplicate(snapshot):
            snapshot["features"].append(json.loads(json.dumps(snapshot["features"][0])))

        for index, (mutate, expected_reason) in enumerate([(move_outside, "ROI"), (bowtie, "无效"), (duplicate, "编号")]):
            with self.subTest(case=index):
                self._rewrite_revision_zero(mutate)
                response = self._preview(1, 0, expected=422)
                self.assertIn(expected_reason, json.dumps(response.get_json()["data"]["details"], ensure_ascii=False))
                self._restore_revision_zero()
        self.assertEqual(self._state(), before_state)  # 预览只读，整轮下来什么都没变

    def test_rollback_refuses_target_larger_than_capacity_allows(self):
        self._save(0, [
            self._feature(class_code=2), self._extra_feature(class_code=2),
            self._extra_feature(class_code=3, feature_id="client-second", origin=(10.0, 1.0)),
        ])  # V1：3 个面
        self._save(1, [self._feature(class_code=3)])  # V2：删到只剩 1 个
        before_state = self._state()
        with patch.object(service, "MAX_FEATURES", 2):
            response = self._preview(2, 1, expected=422)
        self.assertEqual(response.get_json()["data"]["details"]["field"], "feature_collection.features")
        self.assertEqual(self._state(), before_state)

    def test_rollback_to_the_current_revision_is_rejected(self):
        self._save(0, [self._feature(class_code=2)])  # V1
        before_state = self._state()
        response = self._preview(1, 1, expected=422)
        self.assertEqual(response.get_json()["data"]["details"]["field"], "target_revision_no")
        self.assertEqual(self._state(), before_state)

    def test_rollback_restores_holes_multipolygon_class_and_ids(self):
        holes = {
            "type": "Feature", "properties": {"class_code": 1, "feature_id": "client-holes"},
            "geometry": {"type": "Polygon", "coordinates": [
                [[1.0, 1.0], [7.0, 1.0], [7.0, 7.0], [1.0, 7.0], [1.0, 1.0]],
                [[2.0, 2.0], [3.0, 2.0], [3.0, 3.0], [2.0, 3.0], [2.0, 2.0]],
                [[5.0, 5.0], [6.0, 5.0], [6.0, 6.0], [5.0, 6.0], [5.0, 5.0]],
            ]},
        }
        multi = {
            "type": "Feature", "properties": {"class_code": 5, "feature_id": "client-multi"},
            "geometry": {"type": "MultiPolygon", "coordinates": [
                [[[9.0, 1.0], [12.0, 1.0], [12.0, 4.0], [9.0, 4.0], [9.0, 1.0]]],
                [[[9.0, 9.0], [15.0, 9.0], [15.0, 12.0], [9.0, 12.0], [9.0, 9.0]],
                 [[10.0, 10.0], [11.0, 10.0], [11.0, 11.0], [10.0, 11.0], [10.0, 10.0]]],
            ]},
        }
        saved = self._save(0, [holes, multi]).get_json()["data"]["feature_collection"]  # V1
        ids = [feature["properties"]["feature_id"] for feature in saved["features"]]
        self.assertTrue(all(feature_id.startswith(f"manual-{self.result_id}-") for feature_id in ids))  # 保存时拿到正式编号
        self.assertNotEqual(ids[0], ids[1])
        kept = saved["features"][1]
        self._save(1, [{**kept, "properties": {"class_code": 4, "feature_id": ids[1]}}])  # V2：删掉带孔的面，另一个改类
        preview = self._preview(2, 1)
        self.assertEqual(preview["diff"]["counts"], {"added": 1, "removed": 0, "class_changed": 1, "geometry_changed": 0})
        self._rollback(2, 1, preview)
        state = self._state()
        self.assertEqual(state["current_revision_no"], 3)
        self._assert_same_features(state["current"], saved)
        by_id = _signatures(state["current"])
        self.assertEqual(len(by_id[ids[0]][1].interiors), 2)  # 两个内环都在
        self.assertEqual(len(by_id[ids[1]][1].geoms), 2)  # 两个部件都在
        self.assertEqual(len(by_id[ids[1]][1].geoms[1].interiors), 1)
        self.assertEqual((by_id[ids[0]][0], by_id[ids[1]][0]), (1, 5))  # 地类回到 V1
        self.assertEqual([(row[1], row[2].get("target_revision_no")) for row in state["audits"] if row[0] == 3], [("rollback", 1)])
        self._assert_files_match_revision(state, 3)

    def test_stats_sidecar_failure_neither_blocks_save_nor_leaves_wrong_reference(self):
        with patch.object(classification_stats, "_atomic_write_json", side_effect=OSError(28, "模拟统计文件写盘失败")):
            response = self._save(0, [self._feature(class_code=2)])
        self.assertEqual(response.get_json()["data"]["current_revision_no"], 1)
        self.assertFalse(_revision_stats_path(self.project_id, self.result_id, 1).exists())
        self.assertTrue(self._revision_snapshot_path(1).exists())
        db.session.expire_all()
        row = ClassificationResult.query.filter_by(id=self.result_id).first()
        with patch.object(classification_stats, "_atomic_write_json", side_effect=OSError(28, "模拟统计文件写盘失败")):
            stats = resolve_result_stats(self.project_id, row)
        self.assertEqual((stats["revision_no"], stats["feature_count"]), (1, 1))
        self.assertGreater(stats["area_m2"]["building"], 0)  # 读端按当前矢量现算，不引用不存在的 sidecar

    def test_stats_computation_failure_leaves_no_revision(self):
        before_state = self._state()
        with patch.object(classification_stats, "compute_revision_stats", side_effect=TypeError("模拟统计计算失败")):
            self._save(0, [self._feature(class_code=2)], expected=500)
        self.assertEqual(self._state(), before_state)
        self.assertEqual(self._files(), [])

    def test_rollback_revision_is_marked_and_audited(self):
        self._save(0, [])  # V1：清空
        self._rollback(1, 0, self._preview(1, 0))
        listed = self.client.get(self._result_url("/revisions")).get_json()["data"]["revisions"]
        self.assertEqual([(item["revision_no"], item["source"]) for item in listed], [(0, "auto"), (1, "manual"), (2, "rollback")])
        state = self._state()
        self.assertEqual([(row[0], row[1], row[2].get("target_revision_no")) for row in state["audits"]], [
            (0, "baseline_created", None), (1, "manual_save", None), (2, "rollback", 0),
        ])
        audit = next(row[2] for row in state["audits"] if row[0] == 2)
        self.assertEqual((audit["diff"]["complete"], audit["diff"]["counts"]["added"]), (True, 1))
        self.assertEqual(audit["diff"]["changes"][0]["added"], True)

    def test_rollback_and_compare_require_login_and_project_ownership(self):
        self._save(0, [self._feature(class_code=2)])
        preview = self._preview(1, 0)
        other = f"/api/projects/{self.project_id + 100000}/classification-results/{self.result_id}"
        calls = [
            ("POST", "/revisions/rollback-preview", {"base_revision_no": 1, "target_revision_no": 0}),
            ("POST", "/revisions/rollback", self._rollback_body(1, 0, preview)),
            ("GET", "/revisions/compare?from_revision=0&to_revision=1", None),
            ("GET", "/revisions", None),
        ]
        before_state = self._state()
        for method, suffix, body in calls:  # 已登录，但成果不属于路径里的项目：一律 404，不泄露成果是否存在
            response = self.client.open(other + suffix, method=method, json=body)
            self.assertEqual(response.status_code, 404, (suffix, response.data))
        self.assertEqual(self._state(), before_state)
        self.client.post("/api/auth/logout")
        for method, suffix, body in calls:  # 未登录：一律 401
            response = self.client.open(self._result_url(suffix), method=method, json=body)
            self.assertEqual(response.status_code, 401, (suffix, response.data))
        self.assertEqual(self._state(), before_state)


if __name__ == "__main__":
    unittest.main()
