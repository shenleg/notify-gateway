"""通过管理 API 核对内置消息模板的示例数据和各渠道预览。"""

from test_sources import _login


_LIBRARY = '/api/admin/templates'
_BRANCH_LINES = '\n源分支：feature/save\n目标分支：release/1.x'
_PR_LINK = 'https://git.example/lab/game/pulls/9'


def test_builtin_examples(serve, tmp_path):
    """内置模板用自己的示例预览；PR 的两个分支分别展示，其他事件文本不变。"""
    with serve() as client:
        _login(client, tmp_path)
        library = client.get(_LIBRARY).raise_for_status().json()
        samples = client.get(_LIBRARY + '/samples').raise_for_status().json()
        expected = {
            'gitea-push': 'alice 向 lab/game 的 main 分支推送了代码\n修复启动',
            'gitea-pr': 'alice 更新了 lab/game 的合并请求：整理关卡资源' + _BRANCH_LINES,
            'gitea-issue': 'alice 更新了 lab/game 的 Issue：启动时缺少提示',
            'gitea-review': f'alice 更新了评审：整理关卡资源{_BRANCH_LINES}\n可合并',
            'gitea-comment': 'alice 在 lab/game 中评论：请核对日志',
            'event-summary': 'build.failed · alice · build:42',
            'gitea-issue-opened': '【Issue 创建】alice · lab/game #9 修复存档\nhttps://git.example/lab/game/issues/9',
            'gitea-issue-closed': '【Issue 关闭】alice · lab/game #9 修复存档\n创建人：alice\nhttps://git.example/lab/game/issues/9',
            'gitea-issue-comment': 'alice 在 lab/game 中提到了你\n#9 修复存档\nhttps://git.example/lab/game/issues/9\n\n请 @bob 核对存档',
            'gitea-pull-request-comment': f'alice 在 lab/game 中提到了你\n#9 修复存档{_BRANCH_LINES}\n{_PR_LINK}\n\n请 @bob 核对存档',
            'gitea-issue-assigned': '【Issue 指派】alice · lab/game #9 修复存档\n当前被指派人：bob、carol\nhttps://git.example/lab/game/issues/9',
            'gitea-issue-assigned-personal': '【Issue 指派个人提醒】alice · lab/game #9 修复存档\n当前被指派人：bob、carol\nhttps://git.example/lab/game/issues/9',
            'gitea-issue-closed-personal': '【Issue 关闭个人提醒】alice · lab/game #9 修复存档\n创建人：alice\nhttps://git.example/lab/game/issues/9',
        }
        for event, name, before_link, after_link in [
            ('opened', 'PR 创建', '', ''),
            ('closed', 'PR 关闭', '', ''),
            ('reopened', 'PR 重新打开', '', ''),
            ('merged', 'PR 合并', '', ''),
            ('review-requested', '请求评审', '\n被请求评审人：bob', ''),
            ('review-approved', '评审批准', '', '\n请核对存档逻辑'),
            ('review-rejected', '评审要求修改', '', '\n请核对存档逻辑'),
            ('review-comment', '评审仅评论', '', '\n请核对存档逻辑'),
        ]:
            expected[f'gitea-pull-request-{event}'] = (
                f'【{name}】alice · lab/game #9 修复存档{_BRANCH_LINES}{before_link}\n{_PR_LINK}{after_link}'
            )
        build_url = 'https://ci.example.test/job/demo-app/12/'
        for phase, name in [('queued', '排队'), ('started', '开始'), ('completed', '完成'), ('finalized', '最终完成')]:
            key = f'jenkins-build-{phase}'
            sample = samples[key]
            assert sample['type'] == f'jenkins.build.{phase}' and sample['actor'] is None
            finished = phase in ('completed', 'finalized')
            assert sample['data']['build']['status'] == ('SUCCESS' if finished else None)
            expected[key] = f'【Jenkins 构建{name}】demo-app #12'
            if finished:
                expected[key] += '\n结果：SUCCESS\n分支：origin/main'
            expected[key] += f'\n链接：{build_url}'
            if finished:
                expected[key] += f'\n产物：target/app.jar（archive） {build_url}artifact/target/app.jar'
        assert samples.keys() == {item['id'] for item in library} == expected.keys()
        for item in library:
            key = item['id']
            draft = {field: item[field] for field in ('body', 'subject', 'overrides') if field in item}
            preview = client.post(_LIBRARY + '/preview', json={'sample': key, 'draft': draft}).raise_for_status().json()
            assert preview['event'] == samples[key]
            assert {message['body'] for message in preview['messages'].values()} == {expected[key]}
