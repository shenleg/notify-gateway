"""通过管理后台验证 Jenkins 示例的规则草稿、模板预览及副本。"""

import os

from playwright.sync_api import expect, sync_playwright

from test_channels import _create as _channel
from test_jenkins_source import _create as _jenkins, _post, jenkins_adapters
from test_sources import _create as _gitea, _login, _records


_RULES = '/api/admin/rules'
_STAGES = ('queued', 'started', 'completed', 'finalized')


def test_jenkins_examples_in_rules_and_template_library(serve, tmp_path, jenkins_adapters):
    """四个示例按来源展示，生成停用草稿；内置模板可预览缺少可选字段的历史事件并复制。"""
    with serve() as client, sync_playwright() as playwright:
        _login(client, tmp_path)
        gitea = _gitea(client)
        source = _jenkins(client).raise_for_status().json()['id']
        channel = _channel(client, 'http://127.0.0.1:8765/fixture', name='示例渠道')
        origin = str(client.base_url).rstrip('/')
        browser = playwright.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'))
        page = browser.new_page()
        page.context.add_cookies([{'name': 'session', 'value': client.cookies['session'], 'url': origin}])
        page.goto(origin + '/#rules')
        sources = page.get_by_role('combobox', name='事件源', exact=True)
        expect(sources).to_have_value(gitea)
        page.get_by_text('从示例创建', exact=True).click()
        examples = page.get_by_label('选择规则示例')
        expect(examples.get_by_role('option', name='代码推送')).to_have_count(1)
        expect(examples.get_by_role('option', name='Jenkins 构建完成')).to_have_count(0)

        sources.select_option(source)
        page.get_by_text('从示例创建', exact=True).click()
        expect(examples.get_by_role('option')).to_have_count(5)
        for index, stage in enumerate(_STAGES, 1):
            template = f'jenkins-build-{stage}'
            examples.select_option(template)
            dialog = page.get_by_role('dialog', name=f'第 {index} 条规则设置')
            expect(dialog.get_by_label('规则来源')).to_have_value(source)
            expect(dialog.get_by_role('textbox', name='事件类型', exact=True)).to_have_value(f'jenkins.build.{stage}')
            expect(dialog.get_by_label('消息模板')).to_have_value(template)
            expect(dialog.get_by_label('组合条件（JSON）')).to_have_value('[]')
            expect(dialog.get_by_label('启用此规则')).not_to_be_checked()
            choice = dialog.get_by_role('checkbox', name='示例渠道')
            expect(choice).not_to_be_checked()
            choice.check()
            dialog.get_by_role('button', name='完成编辑').click()
        assert client.get(_RULES).raise_for_status().json() == []
        page.get_by_role('button', name='保存所有规则').click()
        expect(page.get_by_text('路由规则已保存', exact=True)).to_be_visible()
        rules = client.get(_RULES).raise_for_status().json()
        assert [(rule['event_type'], rule['enabled'], rule['channel_ids']) for rule in rules] == [
            (f'jenkins.build.{stage}', False, [channel]) for stage in _STAGES]

        # 真实历史事件可能没有结果、SCM 或产物，绝对链接也可能没配置。
        _post(client, source, {'name': 'minimal', 'url': 'job/minimal/', 'build': {
            'number': 1, 'phase': 'COMPLETED', 'timestamp': 1730000000123, 'url': 'job/minimal/1/',
        }}).raise_for_status()
        [event] = _records(client)
        page.get_by_role('link', name='消息模板').click()
        library = page.get_by_label('模板库')
        for stage in _STAGES:
            expect(library.locator(f'option[value="jenkins-build-{stage}"]')).to_have_count(1)
        library.select_option('jenkins-build-completed')
        preview = page.locator('.template-result').first
        expect(preview).to_contain_text('产物：target/app.jar')
        page.get_by_label('预览数据').select_option(event['trace_id'])
        expect(preview).to_contain_text('【Jenkins 构建完成】minimal #1')
        expect(preview).to_contain_text('结果：未提供')
        expect(preview).to_contain_text('构建路径：job/minimal/1/')
        expect(preview).not_to_contain_text('产物：')
        page.get_by_role('button', name='创建副本').click()
        expect(page.get_by_label('模板名称')).to_have_value('Jenkins 构建完成 副本')
        expect(page.get_by_label('通用正文', exact=True)).to_be_editable()
        page.get_by_role('button', name='保存模板').click()
        expect(page.get_by_text('模板已保存', exact=True)).to_be_visible()
        assert not client.get('/api/admin/deliveries').raise_for_status().json()
        browser.close()
