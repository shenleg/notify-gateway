"""提供内置消息模板使用的虚构预览事件。"""

from . import jenkins_examples


_SAMPLE = {'actor': 'alice', 'source_id': 'demo', 'occurred_at': None}
_BRANCHES = {'source_branch': 'feature/save', 'target_branch': 'release/1.x'}
_PR = {'title': '整理关卡资源', **_BRANCHES}


def builtin_samples(templates: list[dict]) -> dict:
    """返回按内置模板 ID 索引的虚构事件，供模板编辑器展示字段和渲染预览。"""
    samples = {
        'gitea-push': _SAMPLE | {
            'type': 'gitea.push', 'event_id': 'push:sample', 'repository': 'lab/game', 'branch': 'main',
            'data': {'head_commit': {'message': '修复启动', 'timestamp': '2026-12-10T12:00:00+08:00'},
                     'commits': [{'message': '添加测试'}, {'message': '修复启动'}]},
        },
        'gitea-pr': _SAMPLE | {
            'type': 'gitea.pull_request.opened', 'event_id': 'pr:sample', 'repository': 'lab/game',
            'data': {'pull_request': _PR},
        },
        'gitea-issue': _SAMPLE | {
            'type': 'gitea.issue.opened', 'event_id': 'issue:sample', 'repository': 'lab/game',
            'data': {'issue': {'title': '启动时缺少提示'}},
        },
        'gitea-review': _SAMPLE | {
            'type': 'gitea.pull_request.review_approved', 'event_id': 'review:sample', 'repository': 'lab/game',
            'data': {'pull_request': _PR, 'review': {'content': '可合并'}},
        },
        'gitea-comment': _SAMPLE | {
            'type': 'gitea.issue.comment', 'event_id': 'comment:sample', 'repository': 'lab/game',
            'data': {'comment': {'body': '请核对日志'}},
        },
        'event-summary': _SAMPLE | {'type': 'build.failed', 'event_id': 'build:42', 'data': {'build': 42}},
        **jenkins_examples.template_samples(),
    }
    for template in templates:
        kind = template.get('event_type')
        if not kind or template['id'] in samples:
            continue
        is_pr = kind.startswith('gitea.pull_request.')
        item = 'pull_request' if is_pr else 'issue'
        location = 'pulls' if is_pr else 'issues'
        example = {'number': 9, 'title': '修复存档', 'html_url': f'https://git.example/lab/game/{location}/9'}
        if is_pr:
            example.update(_BRANCHES)
        data = {item: example, 'author': 'alice', 'assignees': ['bob', 'carol']}
        if template.get('target_field') == 'data.reviewer':
            data['reviewer'] = 'bob'
        elif kind in ('gitea.pull_request.review_approved', 'gitea.pull_request.review_rejected',
                      'gitea.pull_request.review_comment'):
            data['review'] = {'content': '请核对存档逻辑'}
        elif template.get('target_field') == 'data.mentions':
            data |= {'comment': {'body': '请 @bob 核对存档'}, 'mentions': ['bob']}
        samples[template['id']] = _SAMPLE | {
            'type': kind, 'event_id': kind + ':sample', 'repository': 'lab/game', 'data': data,
        }
    return samples
