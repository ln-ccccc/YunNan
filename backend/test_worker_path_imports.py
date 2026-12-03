"""推理 Worker 路径上的模块必须能在 Worker 镜像里导入。

Worker 镜像只装推理依赖，没有 openpyxl 这类只属于 Web 端的包。2026-12-02 发布 8741e72 后，
发布推理成果的模块在顶层间接导入了 openpyxl，生产上每次项目推理都在发布阶段整任务失败
（单元测试跑在带全量依赖的运行镜像里，所以没发现；是隔离栈真实 GPU 验收抓到的）。
这里把 openpyxl、marshmallow 屏蔽掉再重新导入，模拟 Worker 镜像的环境。
"""

import contextlib
import importlib
import sys
import unittest
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parent


def _module_exists(name):
    path = BACKEND_ROOT.joinpath(*name.split("."))
    return path.with_suffix(".py").is_file() or (path / "__init__.py").is_file()


# Worker 执行一个项目推理任务或独立分类任务时会导入的模块（项目流水线、成果发布、独立分类）。
# 只检查当前代码里有的：独立分类的两个模块随它自己的功能分支进入主线
WORKER_PATH_MODULES = [
    name for name in (
        "applications.project_hub.index_series",
        "applications.project_hub.inference_results",
        "applications.kml_roi.pipeline",
        "applications.interface.standalone_results",
        "applications.inference.standalone",
    ) if _module_exists(name)
]
# 只属于 Web 端、Worker 镜像里没有的包
WEB_ONLY_PACKAGES = ["openpyxl", "marshmallow"]


def _touched(name):
    return any(name == module or name.startswith(module + ".") for module in WORKER_PATH_MODULES)


@contextlib.contextmanager
def _reimport_without(modules, packages):
    """移走这些模块的已导入副本、屏蔽指定的包，让 with 块里的导入从头来一遍；结束后原样放回。

    放回时不只还原 sys.modules：导入子模块时 import 机制会把它挂到父包的属性上
    （applications.inference.standalone），后面的测试用 patch("applications.inference.standalone.x") 打补丁
    时走的正是这个属性。父包属性不还原，补丁就会打到一个孤儿模块对象上。
    """
    removed = {name: sys.modules.pop(name) for name in list(sys.modules) if _touched(name)}
    blocked = {package: sys.modules.get(package, "__absent__") for package in packages}
    try:
        for package in packages:
            sys.modules[package] = None   # None：再 import 这个包时直接报 ImportError
        yield
    finally:
        for package, previous in blocked.items():
            if previous == "__absent__":
                sys.modules.pop(package, None)
            else:
                sys.modules[package] = previous
        present = sorted((name for name in sys.modules if _touched(name)), key=lambda name: name.count("."))
        for name in present:
            parent, _, child = name.rpartition(".")
            parent_module = sys.modules.get(parent)
            if name in removed:
                sys.modules[name] = removed[name]
                if parent_module is not None:
                    setattr(parent_module, child, removed[name])
            else:
                # 块里新导入出来的模块：从 sys.modules 和父包属性上一起摘掉
                sys.modules.pop(name, None)
                if parent_module is not None and getattr(parent_module, child, None) is not None:
                    delattr(parent_module, child)


class TestWorkerPathImports(unittest.TestCase):
    def test_worker_path_imports_without_web_only_packages(self):
        with _reimport_without(WORKER_PATH_MODULES, WEB_ONLY_PACKAGES):
            for module in WORKER_PATH_MODULES:
                try:
                    importlib.import_module(module)
                except ImportError as error:
                    self.fail(f"{module} 依赖了 Worker 镜像没有的包：{error}")
            loaded_web_only = [package for package in WEB_ONLY_PACKAGES if sys.modules.get(package) is not None]
            self.assertEqual(loaded_web_only, [], "导入过程中不应加载只属于 Web 端的包")

    def test_context_manager_restores_modules_and_parent_attributes(self):
        # 这个上下文管理器会改动导入状态：先证明它放得回去，否则会连累后面的测试
        module_name = WORKER_PATH_MODULES[0]
        parent_name, _, child_name = module_name.rpartition(".")
        before = importlib.import_module(module_name)

        with _reimport_without(WORKER_PATH_MODULES, WEB_ONLY_PACKAGES):
            inside = importlib.import_module(module_name)
            self.assertIsNot(inside, before, "块里应当是重新导入的新模块")
        self.assertIs(sys.modules[module_name], before)
        self.assertIs(getattr(sys.modules[parent_name], child_name), before, "父包属性也要还原")
        with _reimport_without(["not.a.real.module"], WEB_ONLY_PACKAGES):
            pass


if __name__ == "__main__":
    unittest.main()
