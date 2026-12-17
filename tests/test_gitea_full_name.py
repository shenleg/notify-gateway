"""从签名 Gitea 入站验证用户姓名进入事件记录及消息模板。"""

from test_gitea_lifecycle import _ISSUE, _PR, _REPO
from test_gitea_personal import _REVIEW_REQUEST, _review
from test_sources import _PUSH, _create, _login, _push, _records


def test_push_full_name_is_available_in_historical_preview(serve, tmp_path):
    """回归：Push 里的姓名曾在解析时丢失；保留姓名不能把操作人的账号替换掉。"""
    with serve() as client:
        _login(client, tmp_path)
        source = _create(client)
        payload = _PUSH | {'sender': {'login': 'alice', 'full_name': '张三'},
                           'pusher': {'login': 'bot', 'full_name': '发布机器人'}}
        trace = _push(client, source, payload=payload).raise_for_status().json()['trace_id']
        [record] = _records(client)
        assert record['actor'] == 'alice'
        assert record['data']['sender']['full_name'] == '张三'
        assert record['data']['pusher']['full_name'] == '发布机器人'
        draft = {'body': '{{ data.sender.full_name }} · {{ data.pusher.full_name }}'}
        preview = client.post('/api/admin/templates/preview', json={'trace_id': trace, 'draft': draft})
        assert preview.raise_for_status().json()['messages']['webhook']['body'] == '张三 · 发布机器人'


def test_change_user_names_do_not_replace_routing_accounts(serve, tmp_path):
    """Issue 和 PR 评审保留嵌套用户的姓名，动态通知目标仍按登录名匹配。"""
    with serve() as client:
        _login(client, tmp_path)
        source = _create(client)
        author = {'login': 'alice', 'full_name': '张三'}
        target = {'login': 'dave', 'full_name': '李四'}
        issue = _ISSUE | {'user': author, 'assignees': [target]}
        _push(client, source, payload={'repository': _REPO, 'sender': target, 'action': 'assigned', 'issue': issue},
              headers={'X-Gitea-Event-Type': 'issue_assign', 'X-Gitea-Event': 'issues'}).raise_for_status()
        _review(client, source, _REVIEW_REQUEST, 'review_requested', requested_reviewer=target,
                pull_request=_PR | {'user': author}).raise_for_status()
        records = {event['type']: event['data'] for event in _records(client)}
        assigned = records['gitea.issue.assigned']
        assert assigned['sender']['full_name'] == '李四'
        assert assigned['issue']['user']['full_name'] == '张三'
        assert assigned['issue']['assignees'][0]['full_name'] == '李四'
        assert assigned['assignees'] == ['dave']
        review = records['gitea.pull_request.review_requested']
        assert review['pull_request']['user']['full_name'] == '张三'
        assert review['requested_reviewer']['full_name'] == '李四'
        assert (review['author'], review['reviewer']) == ('alice', 'dave')
