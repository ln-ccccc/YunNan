#!/usr/bin/env python3
"""prebuild_stamp.py 的行为验证：指纹的稳定性、敏感性与写/核对回路。

预构建指纹戳是"切换窗口不编译"的判据，两条底线：
- 同一棵树重复计算必须得到同一个指纹（否则每次启动都会白重建）；
- 任何影响构建产物的输入变了（源码内容、新增文件、config.yaml、构建相关
  环境变量）必须让核对失败（否则旧产物会被当成新的直接服务）。

用法: python deploy/test_prebuild_stamp.py
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = HERE.parent / "docker" / "prebuild_stamp.py"


def seed_base(root: Path):
    """搭一棵最小的前端输入树（frontend 的 INPUTS 全覆盖）。"""
    (root / "config.yaml").write_text("host:\n  backend: 0.0.0.0\nport:\n  frontend: 3000\n", encoding="utf-8")
    (root / "docker").mkdir()
    (root / "docker" / "write-runtime-env.py").write_text("print('runtime env')\n", encoding="utf-8")
    (root / "frontend" / "src" / "views").mkdir(parents=True)
    (root / "frontend" / "src" / "main.js").write_text("console.log('app');\n", encoding="utf-8")
    (root / "frontend" / "src" / "views" / "a.vue").write_text("<template />\n", encoding="utf-8")
    (root / "frontend" / "package.json").write_text('{"name":"geoview"}\n', encoding="utf-8")
    (root / "frontend" / "package-lock.json").write_text('{"lockfileVersion": 3}\n', encoding="utf-8")


class PrebuildStampTests(unittest.TestCase):
    def setUp(self):
        self._old_cwd = os.getcwd()
        self.root = Path(tempfile.mkdtemp(prefix="prebuild-stamp-test-"))
        seed_base(self.root)

    def tearDown(self):
        os.chdir(self._old_cwd)

    def run_tool(self, *arguments):
        process = subprocess.run(
            [sys.executable, str(TOOL)] + [str(item) for item in arguments],
            capture_output=True, timeout=60, env={**os.environ, "PYTHONUTF8": "1"},
        )
        return process

    def write_stamp(self):
        process = self.run_tool("frontend", self.root, "--write", self.root / "frontend" / "dist" / ".prebuilt.json")
        self.assertEqual(process.returncode, 0, process.stderr.decode("utf-8", "replace"))
        return process

    def verify_stamp(self):
        return self.run_tool("frontend", self.root, "--verify", self.root / "frontend" / "dist" / ".prebuilt.json")

    def test_write_then_verify_passes_and_is_stable(self):
        self.write_stamp()
        self.assertEqual(self.verify_stamp().returncode, 0, "写完立刻核对应当一致")
        recorded = json.loads((self.root / "frontend" / "dist" / ".prebuilt.json").read_text(encoding="utf-8"))
        self.write_stamp()  # 同一棵树重算
        again = json.loads((self.root / "frontend" / "dist" / ".prebuilt.json").read_text(encoding="utf-8"))
        self.assertEqual(recorded["fingerprint"], again["fingerprint"], "同一棵树两次指纹必须一致")

    def test_src_content_change_breaks_verify(self):
        self.write_stamp()
        (self.root / "frontend" / "src" / "main.js").write_text("console.log('changed');\n", encoding="utf-8")
        self.assertEqual(self.verify_stamp().returncode, 1, "源码内容变了必须核对失败")

    def test_new_src_file_breaks_verify(self):
        self.write_stamp()
        (self.root / "frontend" / "src" / "new.js").write_text("x\n", encoding="utf-8")
        self.assertEqual(self.verify_stamp().returncode, 1, "新增源码文件必须核对失败")

    def test_config_change_breaks_verify(self):
        self.write_stamp()
        (self.root / "config.yaml").write_text("host:\n  backend: 127.0.0.1\n", encoding="utf-8")
        self.assertEqual(self.verify_stamp().returncode, 1, "config.yaml 变了必须核对失败")

    def test_build_env_change_breaks_verify(self):
        self.write_stamp()
        environment = {**os.environ, "PYTHONUTF8": "1", "MINER_MAP_PROVIDER": "tdt"}
        process = subprocess.run(
            [sys.executable, str(TOOL), "frontend", str(self.root),
             "--verify", str(self.root / "frontend" / "dist" / ".prebuilt.json")],
            capture_output=True, timeout=60, env=environment,
        )
        self.assertEqual(process.returncode, 1, "构建相关环境变量变了必须核对失败")

    def test_missing_and_corrupt_stamp_fail(self):
        self.assertEqual(self.verify_stamp().returncode, 1, "没有戳必须核对失败")
        self.write_stamp()
        stamp = self.root / "frontend" / "dist" / ".prebuilt.json"
        stamp.write_text("{broken json", encoding="utf-8")
        self.assertEqual(self.verify_stamp().returncode, 1, "戳坏了必须核对失败")

    def test_kinds_are_independent(self):
        """miner 的输入变了不影响 frontend 的核对，反之亦然。"""
        self.write_stamp()
        (self.root / "miner" / "src").mkdir(parents=True)
        (self.root / "miner" / "src" / "m.js").write_text("x\n", encoding="utf-8")
        self.assertEqual(self.verify_stamp().returncode, 0, "frontend 的戳不认 miner 的输入")
        miner_stamp = self.root / "miner" / "dist" / ".prebuilt.json"
        process = self.run_tool("miner", self.root, "--write", miner_stamp)
        self.assertEqual(process.returncode, 0, process.stderr.decode("utf-8", "replace"))
        (self.root / "miner" / "src" / "m.js").write_text("y\n", encoding="utf-8")
        process = self.run_tool("miner", self.root, "--verify", miner_stamp)
        self.assertEqual(process.returncode, 1, "miner 自己的输入变了必须核对失败")


if __name__ == "__main__":
    unittest.main(verbosity=2)
