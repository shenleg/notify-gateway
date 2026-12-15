"""离线扩展公开契约；仅依赖 Python 和镜像内的 Pydantic，可单独随开发包分发。"""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib.util import find_spec
from inspect import iscoroutinefunction, signature
from pathlib import Path
from runpy import run_path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, Field, JsonValue, ValidationError, model_validator


Text = Annotated[str, Field(pattern=r'\S')]
Key = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_-]*$')]


class Setting(BaseModel, extra='forbid', strict=True):
    """描述一个文本输入的标签、必填及凭据属性；声明错误抛出 ValidationError。"""

    label: Text
    required: bool = True
    sensitive: bool = False


class Manifest(BaseModel, extra='forbid', strict=True):
    """双向扩展共用的身份、接口版本、依赖模块、表单和脱敏示例；格式错误抛出 ValidationError。"""

    id: Key
    name: Text
    version: Text
    api_version: int
    requires: list[Key] = []
    settings: dict[Key, Setting]
    example: dict[str, JsonValue]

    @property
    def sensitive_fields(self) -> set[str]:
        """返回当前清单声明的敏感字段集合；无额外异常。"""
        return {key for key, field in self.settings.items() if field.sensitive}

    def public_settings(self, values: dict[str, str]) -> dict[str, str]:
        """仅返回 values 中仍声明为普通项的字段；不校验必填，允许展示待修复的旧配置。"""
        return {key: values[key] for key, field in self.settings.items() if not field.sensitive and key in values}

    def split_settings(self, values: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
        """校验完整实例 values，分别返回普通设置和凭据；未知、缺失或空白字段抛 ValueError。"""
        if values.keys() - self.settings.keys():
            raise ValueError('存在未声明的设置项')
        public, secrets = {}, {}
        for key, field in self.settings.items():
            if key not in values and not field.required:
                continue
            value = values.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f'请填写{field.label}')
            target = secrets if field.sensitive else public
            target[key] = value
        return public, secrets


class ChannelManifest(Manifest):
    """渠道清单必须声明固定业务地址，凭据不得放入地址；清单非法抛出 ValidationError。"""

    @model_validator(mode='after')
    def _address(self) -> Self:
        field = self.settings.get('address')
        if not field or not field.required or field.sensitive:
            raise ValueError('渠道必须声明普通必填项 address')
        return self


@dataclass(frozen=True)
class ChannelRequest:
    """一次投递的固定地址、正文及标识；settings 仅含其余当前设置和凭据。构造不执行 I/O。"""

    address: str
    message: str
    notification_id: str
    delivery_id: str
    settings: Mapping[str, str]


SendStatus = Literal['success', 'connection_error', 'temporary', 'unknown', 'permanent']


@dataclass(frozen=True)
class SendResult:
    """保存一次发送的结果分类、安全说明和可选 HTTP 状态码；构造不执行 I/O。"""

    status: SendStatus
    detail: str
    http_status: int | None = None


class SourceManifest(Manifest):
    """来源声明支持的事件和字段路径到说明的映射；格式错误抛出 ValidationError。"""

    events: dict[Text, Text] = Field(min_length=1)
    rule_fields: dict[Text, Text]
    template_variables: dict[Text, Text]

    def event_data(self, event: 'SourceEvent') -> dict:
        """返回已声明且可持久化的 event 信封；入口结果与清单不符或不是标准 JSON 时抛 ValueError。"""
        if not isinstance(event, SourceEvent) or event.type not in self.events:
            raise ValueError('未返回已声明的事件')
        data = event.model_dump()
        # Python 能读写非有限数字，但后台和浏览器拒绝，必须在影响共享列表之前拦截。
        json.dumps(data, allow_nan=False, ensure_ascii=False).encode()
        return data


@dataclass(frozen=True)
class SourceRequest:
    """传入小写请求头、原始报文字节和当前实例设置（含凭据）；构造不执行校验或 I/O。"""

    headers: Mapping[str, str]
    body: bytes
    settings: Mapping[str, str]


class InvalidField(ValueError):
    """用静态路径 path 报告字段缺失或非法；路径会公开给上报方，不得包含字段值或凭据。"""

    def __init__(self, path: str):
        self.path = path
        super().__init__(f'{path} 缺失或格式错误')


class SourceEvent(BaseModel, extra='forbid', strict=True):
    """返回稳定标识、事件类型、发生时间、操作人及业务数据；格式错误抛出 ValidationError。"""

    event_id: Text
    type: Text
    occurred_at: Text | None
    actor: Text | None
    data: dict[str, JsonValue]


@dataclass(frozen=True)
class Adapter[M: Manifest]:
    """关联已校验清单和同步单参数入口；构造不调用入口，无额外异常。"""

    manifest: M
    handler: Callable


API_VERSION = 1  # 对应首版清单和同步单参数调用协议，不按插件自身版本猜测兼容性。


def discover[M: Manifest](root: Path, schema: type[M], entry: str,
                          reserved: set[str]) -> tuple[dict[str, Adapter[M]], dict[str, str]]:
    """按 schema、入口名 entry 和保留标识扫描受信目录 root，返回可用扩展及目录错误。

    不安装依赖、不改变模块搜索路径；缺少目录视为空。单项异常转为安全诊断，非进程沙箱。
    """
    try:
        folders = sorted(root.iterdir())
    except FileNotFoundError:
        return {}, {}
    except OSError:
        return {}, {root.name: '无法读取适配器目录'}
    return _discover(folders, schema, entry, reserved)


def load_adapter[M: Manifest](folder: Path, schema: type[M], entry: str,
                              reserved: set[str]) -> tuple[Adapter[M] | None, str | None]:
    """按 schema、入口名 entry 和保留标识校验单个受信目录 folder，返回扩展或安全错误。"""
    loaded, errors = _discover([folder], schema, entry, reserved, detailed=True)
    return next(iter(loaded.values()), None), errors.get(folder.name)


def _discover[M: Manifest](folders: list[Path], schema: type[M], entry: str,
                           reserved: set[str], *, detailed: bool = False) -> tuple[dict[str, Adapter[M]], dict[str, str]]:
    errors = {}
    candidates = {}
    # 先核对全部身份再执行代码。不能让先扫描到的同名副本拿到既有实例的凭据。
    for folder in folders:
        try:
            if not folder.is_dir():
                continue
            manifest = schema.model_validate_json((folder / 'manifest.json').read_bytes())
            json.dumps(manifest.example, allow_nan=False)
        except ValidationError as exc:
            problem = '清单缺失或格式错误'
            if detailed:
                issue = exc.errors(include_input=False, include_context=False, include_url=False)[0]
                path = '.'.join(map(str, issue['loc'])) or 'manifest.json'
                problem = f'{problem}：{path} ({issue["type"]})'
            errors[folder.name] = problem
            continue
        except (ValueError, OSError, RecursionError):
            errors[folder.name] = '清单缺失或格式错误'
            continue
        key = manifest.id
        if key in reserved:
            errors[folder.name] = f'{key} 与内置适配器冲突'
        elif key in candidates:
            previous, _ = candidates[key]
            errors[folder.name] = errors[previous.name] = f'{key} 标识重复'
        else:
            candidates[key] = folder, manifest

    loaded = {}
    for key, (folder, manifest) in candidates.items():
        if folder.name in errors:
            continue
        if manifest.api_version != API_VERSION:
            errors[folder.name] = f'{key} 接口版本不兼容，要求 {API_VERSION}'
            continue
        try:
            missing = [name for name in manifest.requires if find_spec(name) is None]
            if missing:
                errors[folder.name] = f'{key} 缺少依赖：{", ".join(missing)}'
                continue
            entry_file = folder / 'adapter.py'
            # run_path 也接受目录；入口必须是文件，不能走目录导入分支。
            if not entry_file.is_file():
                errors[folder.name] = f'{key} 加载失败，adapter.py 必须是 Python 源文件'
                continue
            module = run_path(str(entry_file), run_name=f'_{entry}_{key}')
            handler = module.get(entry)
            try:
                signature(handler).bind(None)
                if iscoroutinefunction(handler):
                    raise TypeError
            except (ValueError, TypeError):
                errors[folder.name] = f'{key} 缺少同步单参数入口 {entry}'
                continue
            loaded[key] = Adapter(manifest, handler)
        except ModuleNotFoundError:
            errors[folder.name] = f'{key} 缺少导入依赖'
        except (Exception, SystemExit):
            # 即使是受信代码也不能将异常正文（可能有环境或认证信息）写入日志。
            errors[folder.name] = f'{key} 加载失败，请检查 adapter.py'
    return loaded, errors
