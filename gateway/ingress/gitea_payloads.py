"""Gitea 入站共用的报文模型，只保留事件记录所需的已知字段。"""

from pydantic import BaseModel, Field


class RepositoryPayload(BaseModel):
    """校验仓库标识及名称；字段不合法时抛出 ValidationError。"""

    id: int = Field(strict=True, gt=0)
    full_name: str = Field(pattern=r'\S')
    default_branch: str | None = None


class UserPayload(BaseModel):
    """校验必需的登录名和可选的显示姓名；字段不合法时抛出 ValidationError。"""

    login: str = Field(pattern=r'\S')
    full_name: str | None = None


class _Commit(BaseModel):
    timestamp: str | None = None
    message: str | None = None


class PushPayload(BaseModel):
    """校验 Push 的引用迁移、操作人及可选推送详情；报文不合法时抛出 ValidationError。"""

    repository: RepositoryPayload
    sender: UserPayload
    pusher: UserPayload | None = None
    ref: str = Field(pattern=r'^refs/(heads|tags)/\S+$')
    # Git 对象 ID 可能为 SHA-1 或 SHA-256；全零值表示引用的一端不存在。
    before: str = Field(pattern=r'^[0-9a-f]{40}([0-9a-f]{24})?$')
    after: str = Field(pattern=r'^[0-9a-f]{40}([0-9a-f]{24})?$')
    head_commit: _Commit | None = None
    commits: list[_Commit] | None = None
