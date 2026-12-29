from __future__ import annotations

"""Key 文件生成的项目化框架：通用数据模型、项目接口与注册表。

每个项目（如海尔9603，或未来的其他板卡项目）实现 ``KeyProject``，
在模块导入时调用 ``register_key_project`` 注册；Key 文件生成对话框只依赖
本模块提供的通用接口，不再直接引用具体协议实现。
"""

from dataclasses import dataclass, field
from pathlib import Path

from .command import CommandSpec


@dataclass(frozen=True)
class KeyOptionSpec:
    """Key 类型的一项可编辑参数（如名称、烧录类型等）。"""

    key: str
    label: str
    default: str = ""
    placeholder: str = ""
    tooltip: str = ""
    width: int = 0
    stretch: bool = False
    required: bool = False


@dataclass(frozen=True)
class KeyTypeSpec:
    """一个 Key 类型的 UI 描述与参数集合。"""

    key: str
    label: str
    options: tuple[KeyOptionSpec, ...] = ()

    def option(self, key: str) -> KeyOptionSpec | None:
        for opt in self.options:
            if opt.key == key:
                return opt
        return None

    @property
    def has_name(self) -> bool:
        return self.option("name") is not None


@dataclass
class LoadedKeySource:
    """从磁盘读取并准备好的 Key 源数据。"""

    content: bytes
    meta: dict = field(default_factory=dict)


@dataclass(frozen=True)
class KeyFrameCheck:
    """Provider 返回的帧校验结果（UI 只依赖 valid/detail）。"""

    valid: bool
    detail: str = ""


@dataclass
class KeyGeneration:
    """一次 Key 生成的结果：展示帧、摘要与可直接入库/导出的指令列表。"""

    project_id: str
    kind_key: str
    kind_label: str
    frames: list
    summary: str
    command_specs: list[CommandSpec]
    sequence: object | None = None


class KeyProject:
    """Key 文件生成项目的基类；具体项目覆写所需方法。"""

    id: str = ""
    label: str = ""
    description: str = ""
    help_text: str = ""
    group: str = ""
    generator: str = "key_file"
    directory_tooltip: str = "选择 Key 目录"
    directory_dialog_title: str = "选择 Key 目录"

    def key_types(self) -> tuple[KeyTypeSpec, ...]:
        raise NotImplementedError

    def default_kind_key(self) -> str:
        specs = self.key_types()
        if not specs:
            raise ValueError(f"{self.label} 项目未定义任何 Key 类型")
        return specs[0].key

    def detect_kind(self, path: Path) -> str | None:
        """根据所选路径推断应使用的 Key 类型；返回 None 表示保持当前类型。"""
        return None

    def load_source(self, path: Path, kind_key: str) -> LoadedKeySource:
        raise NotImplementedError

    def generate(self, source: LoadedKeySource, kind_key: str, options: dict[str, str]) -> KeyGeneration:
        raise NotImplementedError

    def check_frame(self, frame: bytes) -> KeyFrameCheck:
        raise NotImplementedError

    def expect_label(self, expect: dict | None) -> str:
        raise NotImplementedError

    def command_specs(self, generation: KeyGeneration) -> list[CommandSpec]:
        """默认直接返回生成结果中的指令列表。"""
        return generation.command_specs


_REGISTRY: dict[str, KeyProject] = {}


def register_key_project(project: KeyProject, *, replace: bool = False) -> None:
    if not project.id:
        raise ValueError("Key 项目必须提供非空 id")
    if project.id in _REGISTRY and not replace:
        raise ValueError(f"Key 项目已注册：{project.id}")
    _REGISTRY[project.id] = project


def unregister_key_project(project_id: str) -> None:
    _REGISTRY.pop(project_id, None)


def list_key_projects() -> list[KeyProject]:
    return list(_REGISTRY.values())


def get_key_project(project_id: str) -> KeyProject:
    try:
        return _REGISTRY[project_id]
    except KeyError as exc:
        raise ValueError(f"未知的 Key 项目：{project_id}") from exc


def default_key_project() -> KeyProject:
    projects = list_key_projects()
    if not projects:
        raise ValueError("尚未注册任何 Key 项目")
    return projects[0]


def _load_builtin_projects() -> None:
    from . import key_projects_haier9603  # noqa: F401  导入即注册内置项目


_load_builtin_projects()
