"""架构守卫：把「按模块写」这条项目基调变成可执行的断言。

这里刻意**不写死模块名**——模块列表从目录发现。新增一个模块时会自动被约束，
而不是等到有人想起来才把它加进某个列表里（V2.59 之前就漏了 market_data /
exchange_quotes / market_calendar / system 四个模块）。

规则分三类：

1. 全局依赖方向：modules / shared 不得依赖 apps；shared 不得依赖 modules；
2. 模块之间：只能依赖对方的 `application` 层，不得直接摸别人的 domain / infrastructure；
3. 模块内部：interfaces 只做协议适配（不碰 sqlalchemy、不碰本模块 infrastructure、
   不直接操作 session），domain 是纯函数（不碰 IO、不依赖任何其他模块），
   infrastructure 不得反向依赖 interfaces。
"""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "src" / "cross_market"
MODULES = ROOT / "modules"
BUSINESS_MODULES = sorted(
    path.name for path in MODULES.iterdir() if path.is_dir() and (path / "__init__.py").exists()
)

LAYERS = ("domain", "application", "infrastructure", "interfaces")
# 允许在 interfaces 层出现的框架：它本来就是 HTTP 适配层。
INTERFACE_ALLOWED_IO = {"fastapi", "starlette"}
IO_PACKAGES = {"sqlalchemy", "redis", "httpx", "pandas", "requests", "fastapi", "starlette"}
SESSION_METHODS = {
    "execute",
    "scalar",
    "scalars",
    "add",
    "add_all",
    "flush",
    "commit",
    "rollback",
    "delete",
    "connection",
    "get",
}


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
            # `from cross_market.modules import portfolio` 这种写法也要算进来。
            if node.module == "cross_market.modules":
                names.extend(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def _module_and_layer(path: Path) -> tuple[str, str]:
    parts = path.relative_to(MODULES).parts
    return parts[0], (parts[1] if len(parts) > 1 else "")


def test_module_list_is_discovered_not_hardcoded():
    """守卫自身：模块发现必须真的发现东西，否则整套断言会静默空转。"""
    assert len(BUSINESS_MODULES) >= 10
    for required in ("analytics", "portfolio", "market_data", "alerts"):
        assert required in BUSINESS_MODULES


def test_every_module_has_application_and_interfaces_layers():
    """模块基调：每个模块都必须有 application 与 interfaces；空层不如没有。"""
    missing = []
    for module in BUSINESS_MODULES:
        for layer in ("application", "interfaces"):
            layer_dir = MODULES / module / layer
            if not layer_dir.is_dir() or not any(layer_dir.rglob("*.py")):
                missing.append(f"{module}/{layer}")
    assert not missing, f"缺少分层目录：{missing}"


def test_no_stray_files_at_module_root():
    """模块根目录只允许 __init__.py；散落的 models.py / service.py 是旧结构的痕迹。"""
    stray = []
    for module in BUSINESS_MODULES:
        for path in (MODULES / module).glob("*.py"):
            if path.name != "__init__.py":
                stray.append(str(path.relative_to(ROOT)))
    assert not stray, f"模块根目录出现散落文件：{stray}"


def test_global_dependency_direction():
    for path in ROOT.rglob("*.py"):
        relative = path.relative_to(ROOT)
        for name in _imports(path):
            if relative.parts[0] in {"modules", "shared"}:
                assert not name.startswith("cross_market.apps"), (path, name)
            if relative.parts[0] == "shared":
                assert not name.startswith("cross_market.modules"), (path, name)
            # 禁止裸相对导入（`from modules.x import`），必须写全 `cross_market.` 前缀。
            assert not name.startswith(("modules.", "apps.", "shared.")), (path, name)
        assert "create_all" not in path.read_text(encoding="utf-8"), path


def test_cross_module_imports_only_touch_application_layer():
    """跨模块只能依赖对方的 application；摸 domain / infrastructure 就是绕过契约。"""
    violations = []
    for path in MODULES.rglob("*.py"):
        source_module, _ = _module_and_layer(path)
        for name in _imports(path):
            if not name.startswith("cross_market.modules."):
                continue
            parts = name.split(".")
            if len(parts) < 4 or parts[2] == source_module:
                continue
            if parts[3] != "application":
                violations.append(f"{path.relative_to(ROOT)} -> {name}")
    assert not violations, f"跨模块越层依赖：{violations}"


def test_interfaces_layer_is_thin_adapter():
    """interfaces 只做协议适配：不碰 ORM、不碰本模块 infrastructure、不直接操作 session。"""
    violations = []
    for module in BUSINESS_MODULES:
        for path in (MODULES / module / "interfaces").rglob("*.py"):
            for name in _imports(path):
                root = name.split(".")[0]
                if root in IO_PACKAGES and root not in INTERFACE_ALLOWED_IO:
                    violations.append(f"{path.relative_to(ROOT)} 引入 {name}")
                if name.startswith(f"cross_market.modules.{module}.infrastructure"):
                    violations.append(f"{path.relative_to(ROOT)} 直连本模块 infrastructure：{name}")
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in SESSION_METHODS
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "session"
                ):
                    violations.append(f"{path.relative_to(ROOT)}:{node.lineno} 直接调用 session")
    assert not violations, f"interfaces 层越界：{violations}"


def test_domain_layer_is_pure():
    """domain 是纯函数层：不碰 IO、不依赖任何其他模块（含 shared 之外的第三方框架）。"""
    violations = []
    for module in BUSINESS_MODULES:
        domain_dir = MODULES / module / "domain"
        if not domain_dir.is_dir():
            continue
        for path in domain_dir.rglob("*.py"):
            for name in _imports(path):
                if name.split(".")[0] in IO_PACKAGES:
                    violations.append(f"{path.relative_to(ROOT)} 引入 IO：{name}")
                if name.startswith("cross_market.modules."):
                    parts = name.split(".")
                    if len(parts) > 2 and parts[2] != module:
                        violations.append(f"{path.relative_to(ROOT)} 依赖其他模块：{name}")
                if name.startswith("cross_market.shared."):
                    # shared 只允许纯工具（identifier / exception），不允许数据库与配置。
                    assert name.split(".")[-1] not in {"database", "config"}, (path, name)
    assert not violations, f"domain 层不纯：{violations}"


def test_infrastructure_does_not_depend_on_interfaces():
    violations = []
    for module in BUSINESS_MODULES:
        for path in (MODULES / module / "infrastructure").rglob("*.py"):
            for name in _imports(path):
                if ".interfaces" in name:
                    violations.append(f"{path.relative_to(ROOT)} -> {name}")
    assert not violations, f"infrastructure 反向依赖 interfaces：{violations}"


@pytest.mark.parametrize("legacy", ["models.py", "schemas.py", "service.py"])
def test_watchlist_flat_legacy_layout_is_gone(legacy):
    """watchlist 曾用扁平结构，后来拆成标准分层；这条防止回退。"""
    assert not (MODULES / "watchlist" / legacy).exists()


def test_shared_does_not_know_business_vocabulary():
    database = (ROOT / "shared" / "database.py").read_text(encoding="utf-8")
    for word in ("watchlist", "portfolio", "alerts", "analytics", "quote"):
        assert word not in database, word


# apps 是编排层：构造基础设施适配器（WS 客户端、事件总线、探针、通知通道）属于依赖注入，
# 但直接引 ORM 模型或仓储去查业务表不是——那说明业务查询被写在了模块之外。
APP_FORBIDDEN_INFRASTRUCTURE = ("infrastructure.models", "infrastructure.repository")


def test_apps_do_not_query_business_tables_directly():
    """apps 只能编排：不得引模块的 ORM 模型 / 仓储，业务查询必须留在模块 application 层。

    这条是 V2.60 那个 `select(Security).join(AlertRule)` 的回归守卫。
    """
    violations = []
    for path in (ROOT / "apps").rglob("*.py"):
        for name in _imports(path):
            if not name.startswith("cross_market.modules."):
                continue
            if any(marker in name for marker in APP_FORBIDDEN_INFRASTRUCTURE):
                violations.append(f"{path.relative_to(ROOT)} -> {name}")
    assert not violations, f"apps 直连模块持久化层：{violations}"
