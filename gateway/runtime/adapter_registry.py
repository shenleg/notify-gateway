"""合并发现镜像受信内置适配器与管理员挂载的外置适配器。"""

from dataclasses import dataclass
from pathlib import Path
from typing import Generic, TypeVar

from gateway.adapter_sdk import Adapter, Manifest, discover

M = TypeVar('M', bound=Manifest)


@dataclass(frozen=True)
class Registry(Generic[M]):
    """保存一类适配器的可用目录、公开错误和启动日志；不修改输入或执行额外 I/O。"""

    adapters: dict[str, Adapter[M]]
    errors: dict[str, str]
    diagnostics: list[str]


def load(builtin_root: Path, external_root: Path, schema: type[M], entry: str,
         reserved: set[str], label: str) -> Registry[M]:
    """从两个独立目录加载适配器，内置优先且外置冲突在加载代码前拒绝。

    builtin_root 和 external_root 分别指向该类适配器目录；label 用于日志中的“来源/渠道”。
    无法读取目录或单项清单错误保留为安全诊断，不抛出适配器异常。
    """
    builtins, builtin_errors = discover(builtin_root, schema, entry, reserved)
    # 内置标识也加入保留集，避免同名外置目录在清单校验后执行代码或覆盖受信实现。
    external, external_errors = discover(external_root, schema, entry, reserved | set(builtins))
    errors = external_errors | {f'内置/{name}': problem for name, problem in builtin_errors.items()}
    diagnostics = [f'内置{label} {name} · {problem}' for name, problem in builtin_errors.items()]
    diagnostics += [f'外置{label} {name} · {problem}' for name, problem in external_errors.items()]
    return Registry(builtins | external, errors, diagnostics)
