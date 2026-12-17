"""Gitea 入站共用的报文模型，只保留事件记录所需的已知字段。"""

from pydantic import BaseModel, Field, computed_field


class RepositoryPayload(BaseModel):
    """校验仓库标识及名称；字段不合法时抛出 ValidationError。"""

    id: int = Field(strict=True, gt=0)
    full_name: str = Field(pattern=r'\S')
    default_branch: str | None = None


class UserPayload(BaseModel):
    """校验必需的登录名和可选的显示姓名；字段不合法时抛出 ValidationError。"""

    login: str = Field(pattern=r'\S')
    full_name: str | None = None


class ItemPayload(BaseModel):
    """校验 Issue 和 PR 共享的标识、标题、链接和作者；字段不合法时抛出 ValidationError。"""

    id: int = Field(strict=True, gt=0)
    number: int = Field(strict=True, gt=0)
    title: str = Field(pattern=r'\S')
    html_url: str = Field(pattern=r'^https?://[^\s]+$')
    user: UserPayload
    created_at: str | None = None
    updated_at: str | None = None
    closed_at: str | None = None


class _BranchPayload(BaseModel):
    ref: str | None = None
    label: str | None = None

    def branch_name(self) -> str | None:
        """返回实际分支名；没有分支名时返回 None。"""
        # 源分支不存在时 Gitea 可用 refs/pull/... 指向提交，真实分支名还在 label 中。
        if self.ref and not self.ref.startswith('refs/pull/'):
            return self.ref
        return self.label or None


class PullRequestPayload(ItemPayload):
    """校验 PR 快照并导出可用的源、目标分支名；字段不合法时抛出 ValidationError。"""

    merged: bool | None = Field(default=None, strict=True)
    merged_at: str | None = None
    merge_commit_sha: str | None = None
    head: _BranchPayload | None = Field(default=None, exclude=True)
    base: _BranchPayload | None = Field(default=None, exclude=True)

    @computed_field
    @property
    def source_branch(self) -> str | None:
        """返回 PR 源分支名；上游未提供时返回 None。"""
        return self.head.branch_name() if self.head is not None else None

    @computed_field
    @property
    def target_branch(self) -> str | None:
        """返回 PR 目标分支名；上游未提供时返回 None。"""
        return self.base.branch_name() if self.base is not None else None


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
