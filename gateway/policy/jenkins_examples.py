"""提供 Jenkins 四个构建阶段的消息模板、规则示例和虚构预览事件。"""

_STAGES = (
    ('queued', '排队'),
    ('started', '开始'),
    ('completed', '完成'),
    ('finalized', '最终完成'),
)
_JOB_LINE = '{{ data.job.name }} #{{ data.build.number }}'
_LINK = ('{% if data.build.full_url | default("") %}\n链接：{{ data.build.full_url }}'
         '{% else %}{% if data.build.url | default("") %}\n构建路径：{{ data.build.url }}{% endif %}{% endif %}')
_BRANCH = '{% if data.scm.branch | default("") %}\n分支：{{ data.scm.branch }}{% endif %}'
_RESULT = '\n结果：{{ data.build.status | default("未提供") }}'
_ARTIFACTS = ('{% if data.artifact_links | default("") %}{% for artifact in data.artifact_links %}'
              '\n产物：{{ artifact.name }}（{{ artifact.location }}） {{ artifact.url }}'
              '{% endfor %}{% endif %}')


def template_examples() -> list[dict]:
    """返回四个阶段的内置模板及规则草稿元数据，不创建或启用规则。"""
    return [
        {'id': f'jenkins-build-{phase}', 'name': f'Jenkins 构建{label}',
         'source_type': 'jenkins-notification', 'event_type': f'jenkins.build.{phase}',
         'subject': f'Jenkins 构建{label} · {_JOB_LINE}',
         'body': f'【Jenkins 构建{label}】{_JOB_LINE}'
                 + (_RESULT if phase in ('completed', 'finalized') else '') + _BRANCH + _LINK + _ARTIFACTS,
         'rule_example': {'conditions': []}}
        for phase, label in _STAGES
    ]


def template_samples() -> dict:
    """返回按模板 ID 索引的虚构构建事件；构建结束前不提供结果和归档链接。"""
    path = 'job/demo-app/12/'
    url = f'https://ci.example.test/{path}'
    artifact = f'{url}artifact/target/app.jar'
    samples = {}
    for phase, _ in _STAGES:
        build = {'number': 12, 'phase': phase.upper(), 'status': None, 'url': path, 'full_url': url}
        data = {'job': {'name': 'demo-app'}, 'build': build}
        if phase in ('completed', 'finalized'):
            build['status'] = 'SUCCESS'
            data.update({'scm': {'branch': 'origin/main'},
                         'artifacts': {'target/app.jar': {'archive': artifact}},
                         'artifact_links': [{'name': 'target/app.jar', 'location': 'archive', 'url': artifact}]})
        samples[f'jenkins-build-{phase}'] = {
            'source_id': 'demo', 'event_id': f'jenkins:{phase}:sample',
            'type': f'jenkins.build.{phase}', 'actor': None, 'occurred_at': None, 'data': data,
        }
    return samples
