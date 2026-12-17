"""通过管理 API、浏览器和真实接收端核对消息模板配置与输出。"""

import os

import yaml
from playwright.sync_api import expect, sync_playwright

from gateway.policy.templates import render_message

from test_channels import _receiver
from test_delivery import _MAIN, _RULES, _bind, _push_route, _save_push, _wait_task
from test_sources import _ACCOUNT, _SECRET, _login, _push, _records


_LIBRARY = '/api/admin/templates'


def test_copy_builtin(serve, tmp_path):
    """内置中文模板只读，副本可独立修改，变更写入 YAML 和审计。"""
    with serve() as client:
        assert client.get(_LIBRARY).status_code == 401
        _login(client, tmp_path)
        builtins = client.get(_LIBRARY).raise_for_status().json()
        assert {item['id'] for item in builtins} >= {'gitea-push', 'gitea-pr', 'gitea-issue', 'gitea-review', 'gitea-comment'}
        push = next(item for item in builtins if item['id'] == 'gitea-push')
        assert push['builtin'] and '推送' in push['body']
        form = {'name': '发布组', 'body': push['body']}
        assert client.put(_LIBRARY + '/gitea-push', json=form).status_code == 422
        created = client.post(_LIBRARY, json=form).raise_for_status().json()
        key = created['id']
        custom = form | {'body': '已发布', 'overrides': {'webhook': '发布通知'}, 'subject': '版本发布'}
        client.put(f'{_LIBRARY}/{key}', json=custom).raise_for_status()
        assert client.get(_LIBRARY).json() == builtins + [custom | {'id': key, 'builtin': False}]
        assert yaml.safe_load((tmp_path / 'config/gateway.yaml').read_text())['templates'] == [custom | {'id': key}]
        audit = client.get('/api/admin/audit').json()
        assert [row['action'] for row in audit[:2]] == ['template.update', 'template.create']


def test_yaml_reports_template_location(serve, tmp_path):
    """YAML 和表单共用模板校验，错误能定位到具体模板，且不会替换运行版本。"""
    with serve() as client:
        _login(client, tmp_path)
        template = {'id': 'release', 'name': '发布', 'body': '原正文'}
        url = '/api/admin/config'
        baseline = client.get(url).raise_for_status().json()
        data = yaml.safe_load(baseline['yaml']) | {'templates': [template]}
        saved = client.put(url, json={'version': baseline['version'], 'yaml': yaml.safe_dump(data)}).raise_for_status().json()
        bad = template | {'body': False}
        data['templates'] = [bad]
        response = client.put(url, json={'version': saved['version'], 'yaml': yaml.safe_dump(data)})
        assert response.status_code == 422 and 'templates.[0].body' in response.text
        assert client.get(url).json() == saved
        assert client.get(_LIBRARY).json()[-1] == template | {'builtin': False}


def test_builtin_examples(serve, tmp_path):
    """每个内置模板都能用自己的脱敏示例预览，不依赖真实事件源。"""
    with serve() as client:
        _login(client, tmp_path)
        library = client.get(_LIBRARY).raise_for_status().json()
        samples = client.get(_LIBRARY + '/samples').raise_for_status().json()
        expected = {
            'gitea-push': 'alice 向 lab/game 的 main 分支推送了代码\n修复启动',
            'gitea-pr': 'alice 更新了 lab/game 的合并请求：整理关卡资源',
            'gitea-issue': 'alice 更新了 lab/game 的 Issue：启动时缺少提示',
            'gitea-review': 'alice 更新了评审：整理关卡资源\n可合并',
            'gitea-comment': 'alice 在 lab/game 中评论：请核对日志',
            'event-summary': 'build.failed · alice · build:42',
            'gitea-pull-request-opened': '【PR 创建】alice · lab/game #9 修复存档\nhttps://git.example/lab/game/pulls/9',
            'gitea-pull-request-closed': '【PR 关闭】alice · lab/game #9 修复存档\nhttps://git.example/lab/game/pulls/9',
            'gitea-pull-request-reopened': '【PR 重新打开】alice · lab/game #9 修复存档\nhttps://git.example/lab/game/pulls/9',
            'gitea-pull-request-merged': '【PR 合并】alice · lab/game #9 修复存档\nhttps://git.example/lab/game/pulls/9',
            'gitea-issue-opened': '【Issue 创建】alice · lab/game #9 修复存档\nhttps://git.example/lab/game/issues/9',
            'gitea-issue-closed': '【Issue 关闭】alice · lab/game #9 修复存档\n创建人：alice\nhttps://git.example/lab/game/issues/9',
            'gitea-issue-comment': 'alice 在 lab/game 中提到了你\n#9 修复存档\nhttps://git.example/lab/game/issues/9\n\n请 @bob 核对存档',
            'gitea-pull-request-comment': 'alice 在 lab/game 中提到了你\n#9 修复存档\nhttps://git.example/lab/game/pulls/9\n\n请 @bob 核对存档',
            'gitea-issue-assigned': '【Issue 指派】alice · lab/game #9 修复存档\n当前被指派人：bob、carol\nhttps://git.example/lab/game/issues/9',
            'gitea-pull-request-review-requested': '【请求评审】alice · lab/game #9 修复存档\n被请求评审人：bob\nhttps://git.example/lab/game/pulls/9',
            'gitea-pull-request-review-approved': '【评审批准】alice · lab/game #9 修复存档\nhttps://git.example/lab/game/pulls/9\n请核对存档逻辑',
            'gitea-pull-request-review-rejected': '【评审要求修改】alice · lab/game #9 修复存档\nhttps://git.example/lab/game/pulls/9\n请核对存档逻辑',
            'gitea-pull-request-review-comment': '【评审仅评论】alice · lab/game #9 修复存档\nhttps://git.example/lab/game/pulls/9\n请核对存档逻辑',
            'gitea-issue-assigned-personal': '【Issue 指派个人提醒】alice · lab/game #9 修复存档\n当前被指派人：bob、carol\nhttps://git.example/lab/game/issues/9',
            'gitea-issue-closed-personal': '【Issue 关闭个人提醒】alice · lab/game #9 修复存档\n创建人：alice\nhttps://git.example/lab/game/issues/9',
        }
        assert samples.keys() == {item['id'] for item in library} == expected.keys()
        for item in library:
            key = item['id']
            draft = {field: item[field] for field in ('body', 'subject', 'overrides') if field in item}
            preview = client.post(_LIBRARY + '/preview', json={'sample': key, 'draft': draft}).raise_for_status().json()
            assert preview['event'] == samples[key]
            assert preview['messages']['webhook']['body'] == expected[key]


def test_channel_preview(serve, tmp_path):
    """示例变量、分支、列表、默认值与格式化在正文和邮件主题可共用，预览不落库。"""
    with serve() as client:
        _login(client, tmp_path)
        draft = {'body': '{% if branch %}{{ branch | upper }}{% else %}标签{% endif %}：'
                         '{% for commit in data.commits %}{{ commit.message | trim }}；{% endfor %}'
                         '{{ data.missing | default("无备注") }}',
                 'overrides': {'webhook': '{{ data.commits.0.message }}', 'smtp': '请检查 {{ repository }}'},
                 'subject': '{{ actor | upper }} · {{ data.head_commit.timestamp | date("%m月%d日") }}'}
        preview = client.post(_LIBRARY + '/preview', json={'draft': draft}).raise_for_status().json()
        assert preview['event']['data']['head_commit']['message'] == '修复启动'
        assert preview['messages'] == {
            'lan': {'body': 'MAIN：添加测试；修复启动；无备注', 'subject': None},
            'webhook': {'body': '添加测试', 'subject': None},
            'smtp': {'body': '请检查 lab/game', 'subject': 'ALICE · 12月10日'},
        }
        assert client.get('/api/admin/events').json() == client.get('/api/admin/deliveries').json() == []
        assert 'templates' not in yaml.safe_load((tmp_path / 'config/gateway.yaml').read_text())


def test_restricted_syntax(serve, tmp_path):
    """未命中的分支也必须检查，配置和预览拒绝脚本、头注入和无界嵌套且标明位置。"""
    with serve() as client:
        _login(client, tmp_path)
        for invalid in ['{{ actor.upper() }}', '{{ actor.__class__ }}', '{% import os %}',
                        '{{ actor | date("%9999999Y") }}', '{% if actor %}', '{{ actor',
                        '{% if actor %}' * 40 + '{% endif %}' * 40]:
            draft = {'body': '通知\n  ' + invalid}
            preview = client.post(_LIBRARY + '/preview', json={'draft': draft})
            assert preview.status_code == 422 and '通用正文 第 2 行' in preview.text
            saved = client.post(_LIBRARY, json=draft | {'name': '无效'})
            assert saved.status_code == 422 and '第 2 行' in saved.text
        for change in [{'overrides': {'lan': '{% if actor %}A{% else %}{{ f() }}{% endif %}'}},
                       {'subject': '主题\r\nBcc: test@example.test'}]:
            assert client.post(_LIBRARY, json={'name': '非法', 'body': '正常'} | change).status_code == 422
        assert all(t['builtin'] for t in client.get(_LIBRARY).json())
        # 循环体即使不输出，也必须在组合展开时有上限。
        loop = '{% for c in data.commits %}' * 15 + '{% endfor %}' * 15
        result = client.post(_LIBRARY + '/preview', json={'draft': {'body': loop}})
        assert result.status_code == 422 and '上限' in result.text


def test_final_content_for_routing():
    """相同事件和渠道中，模板标识不影响内容等价，不同正文或邮件主题必须可区分。"""
    event = {'type': 'build.failed', 'actor': None, 'event_id': 'build:42', 'data': {'name': '发布构建'}}
    config = {'templates': [
        {'id': 'team', 'body': '失败：{{ data.name }}', 'subject': '组内提醒'},
        {'id': 'same-content', 'body': '失败：发布构建'},
        {'id': 'action', 'body': '请检查 {{ data.name }}', 'subject': '请处理'},
        {'id': 'different-subject', 'body': '失败：发布构建', 'subject': '请处理'},
    ]}
    team = render_message(event, config, 'team', 'webhook')
    action = render_message(event, config, 'action', 'webhook')
    assert team.body == '失败：发布构建' and action.body == '请检查 发布构建'
    assert {team, render_message(event, config, 'same-content', 'webhook'), action} == {team, action}
    assert len({render_message(event, config, key, 'smtp') for key in ('team', 'different-subject')}) == 2
    default = render_message(event, config, None, 'webhook')
    assert default.body == 'build.failed · 未知操作人 · build:42'


def test_history_and_delivery(serve, tmp_path):
    """规则按引用冻结渠道正文；同一事件再预览不新增投递、不泄露凭据、不解释字段中的模板。"""
    with _receiver() as (url, received), serve() as client:
        _login(client, tmp_path)
        form = _bind(client, url)
        draft = {'body': '{{ repository }}', 'overrides': {
            'webhook': '{% for c in data.commits %}{{ c.message }}；{% endfor %}'}}
        template = client.post(_LIBRARY, json=draft | {'name': '变更清单'}).raise_for_status().json()
        assert _save_push(client, form | {'template_id': 'no-such-id'}).status_code == 422
        bound = form | {'template_id': template['id']}
        _save_push(client, bound).raise_for_status()
        assert client.get(_RULES).raise_for_status().json() == [_push_route(bound)]
        payload = _MAIN | {'commits': [{'message': '{{ actor }}', 'secret': 'private-test'}, {'message': '修复启动'}]}
        trace = _push(client, form['source_id'], payload=payload).raise_for_status().json()['trace_id']
        task = _wait_task(client, trace, 'success')
        events = _records(client)
        request = {'trace_id': trace, 'draft': draft}
        preview = client.post(_LIBRARY + '/preview', json=request).raise_for_status()
        assert preview.json()['event']['source_id'] == form['source_id']
        assert preview.json()['messages']['webhook']['body'] == task['message'] == '{{ actor }}；修复启动；'
        assert preview.json()['messages']['lan']['body'] == 'lab/game'
        assert [body['message'] for _, _, body in received] == [task['message']]
        assert client.get('/api/admin/deliveries').json() == [task] and _records(client) == events
        assert client.post(_LIBRARY + '/preview', json=request | {'trace_id': 'absent'}).status_code == 404
        config = (tmp_path / 'config/gateway.yaml').read_text()
        for secret in (_SECRET, 'private-test', 'example-channel'):
            assert secret not in config + preview.text + client.get('/api/admin/audit').text

        # 在原地址绑定第二份模板；之前的任务和历史预览不因规则改绑而被改写。
        alternate = {'body': '仓库 {{ repository }}', 'overrides': {'webhook': '待检查 {{ branch }}'}}
        second = client.post(_LIBRARY, json=alternate | {'name': '运维提醒'}).raise_for_status().json()
        _save_push(client, form | {'template_id': second['id']}).raise_for_status()
        preview = client.post(_LIBRARY + '/preview', json={'trace_id': trace, 'draft': alternate}).raise_for_status().json()
        assert preview['messages']['webhook']['body'] == '待检查 main'
        assert client.get('/api/admin/deliveries').json() == [task] and len(received) == 1
        new_trace = _push(client, form['source_id'], payload=payload | {'after': 'd' * 40}).json()['trace_id']
        new_task = _wait_task(client, new_trace, 'success')
        assert task['address'] == new_task['address'] == url
        assert [body['message'] for _, _, body in received] == [task['message'], '待检查 main']


def test_missing_field_isolated(serve, tmp_path):
    """未提供提交时指出字段和行列，不投递残缺消息，也不阻塞下一条事件。"""
    with _receiver() as (url, received), serve() as client:
        _login(client, tmp_path)
        form = _bind(client, url)
        draft = {'body': '更新\n  {{ data.head_commit.message }}'}
        template = client.post(_LIBRARY, json=draft | {'name': '提交'}).raise_for_status().json()
        _save_push(client, form | {'template_id': template['id']}).raise_for_status()
        payload = _MAIN | {'head_commit': None, 'after': 'f' * 40}
        trace = _push(client, form['source_id'], payload=payload).raise_for_status().json()['trace_id']
        preview = client.post(_LIBRARY + '/preview', json={'draft': draft, 'trace_id': trace})
        detail = '通用正文 第 2 行，第 3 列：缺失字段 data.head_commit.message'
        assert preview.status_code == 422 and detail in preview.text
        [failed] = _records(client)
        assert detail in failed['reason'] and not received
        good = _push(client, form['source_id'], payload=_MAIN).raise_for_status().json()['trace_id']
        assert _wait_task(client, good, 'success')['message'] == '更新\n  修复启动'
        assert len(received) == 1


def test_editor_and_binding(serve, tmp_path):
    """浏览器从内置模板创建副本，切换预览数据、追踪错误、绑定规则并核对实收内容。"""
    with _receiver() as (url, received), serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        form = _bind(client, url)
        client.put('/api/admin/logs/settings', json={'sensitive_fields': ['event_id']}).raise_for_status()
        payload = _MAIN | {'sender': {'login': 'bob'}}
        trace = _push(client, form['source_id'], payload=payload).raise_for_status().json()['trace_id']
        _save_push(client, form | {'enabled': False}).raise_for_status()
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.goto(str(client.base_url))
        page.get_by_label('管理员账号').fill(_ACCOUNT['username'])
        page.get_by_label('密码', exact=True).fill(_ACCOUNT['password'])
        page.get_by_role('button', name='登录', exact=True).click()
        page.get_by_role('link', name='消息模板').click(timeout=4000)
        expect(page.get_by_text('data.commits.0.message', exact=True)).to_be_visible()
        page.get_by_label('模板库').select_option('gitea-pr')
        expect(page.get_by_text('data.pull_request.title', exact=True)).to_be_visible()
        page.get_by_label('模板库').select_option('gitea-push')
        page.get_by_role('button', name='创建副本').click()
        page.get_by_label('模板名称').fill('联调模板')
        body = page.get_by_label('通用正文', exact=True)
        body.fill('来自 {{ actor }}')
        expect(page.get_by_text('来自 alice', exact=True).first).to_be_visible()
        page.get_by_label('预览数据').select_option(trace)
        expect(page.get_by_text('来自 bob', exact=True).first).to_be_visible()
        expect(page.get_by_role('definition').filter(has_text='***')).to_be_visible()
        # 列表也已脱敏，不能再用列表返回值代替虚构样本的原始业务标识。
        assert _records(client)[0]['event_id'] == '***'
        original_id = 'push:3dfa096b85ef8b4018632e8799c2bb19265be1f3feca1671113b2925f3c92386'
        assert original_id not in page.locator('dl').inner_text()
        body.fill('通知\n{{ data.missing }}')
        expect(page.get_by_role('alert')).to_contain_text('第 2 行，第 1 列：缺失字段 data.missing')
        expect(page.get_by_text('bob', exact=True).first).to_be_visible()
        body.fill('变更 {{ branch }}')
        page.get_by_label('Webhook 正文', exact=True).fill('推送：{{ actor }}')
        page.get_by_label('邮件主题', exact=True).fill('通知 {{ repository }}')
        expect(page.get_by_text('通知 lab/game', exact=True)).to_be_visible()
        expect(page.get_by_text('推送：bob', exact=True)).to_be_visible()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.get_by_role('button', name='保存模板').click()
        expect(page.get_by_text('模板已保存')).to_be_visible()
        assert not received
        [copy] = yaml.safe_load((tmp_path / 'config/gateway.yaml').read_text())['templates']
        page.get_by_role('link', name='通知规则').click()
        page.get_by_role('button', name='第 1 条规则设置：').click()
        rule = page.get_by_role('group', name='第 1 条规则', exact=True)
        expect(rule.get_by_label('规则标识')).to_have_value('push_rule')
        expect(rule.get_by_label('事件类型', exact=True)).to_have_value('gitea.push')
        rule.get_by_label('消息模板').select_option(copy['id'])
        rule.get_by_label('启用此规则').check()
        page.get_by_role('button', name='完成编辑').click()
        page.get_by_role('button', name='保存路由规则').click()
        expect(page.get_by_role('status').get_by_text('路由规则已保存')).to_be_visible()
        second = _push(client, form['source_id'], payload=payload | {'after': 'e' * 40}).json()['trace_id']
        assert _wait_task(client, second, 'success')['message'] == '推送：bob'
        browser.close()
