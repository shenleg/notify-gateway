"""统一管理记录的时间、关键词、分页与脱敏导出协议。"""

import csv
import io
import json
from datetime import UTC, datetime
from unicodedata import normalize

from fastapi import HTTPException, Request, Response


DEFAULT_PAGE_SIZE = 100  # 兼容已有接口的首屏上限，同时限制单次列表开销。


def time_filters(column, filters):
    """返回固定时间列的筛选条件和绑定值；时间必须带时区，无效区间返回 HTTP 422。"""
    bounds = {}
    for key in ('from', 'to'):
        if key not in filters:
            continue
        try:
            value = datetime.fromisoformat(filters[key])
            if value.tzinfo is None:
                raise ValueError
            bounds[key] = value.astimezone(UTC)
        except (ValueError, OverflowError):
            raise HTTPException(422, '时间需为带时区的 ISO 8601 日期时间') from None
    if 'from' in bounds and 'to' in bounds and bounds['from'] > bounds['to']:
        raise HTTPException(422, '开始时间不能晚于结束时间')
    ops = {'from': '>=', 'to': '<='}
    # 持久化时间统一为 UTC；去掉偏移后，整秒与带小数的同一秒才按字面顺序排列。
    utc = f"replace({column}, '+00:00', '')"
    return ([utc + ops[key] + '?' for key in bounds],
            [value.replace(tzinfo=None).isoformat() for value in bounds.values()])


def matches_keyword(record, keyword):
    """检查脱敏记录是否包含不区分大小写的字面关键词；非 JSON 记录会抛出 TypeError。"""
    if isinstance(record, dict):
        return any(matches_keyword(key, keyword) or matches_keyword(value, keyword)
                   for key, value in record.items())
    if isinstance(record, list):
        return any(matches_keyword(value, keyword) for value in record)
    text = record if isinstance(record, str) else json.dumps(record)
    return keyword in text.casefold()


def list_response(request: Request, query, *, legacy_limit=DEFAULT_PAGE_SIZE):
    """以 query 读取列表；显式分页返回 items 和 has_more，旧调用保留数组，参数无效返回 HTTP 422。"""
    filters = request.query_params
    if 'page' not in filters and 'page_size' not in filters:
        return query(filters, limit=legacy_limit, offset=0)
    try:
        page = int(filters.get('page', '1'))
        size = int(filters.get('page_size', str(DEFAULT_PAGE_SIZE)))
        if not 1 <= page <= 2**31 - 1 or not 1 <= size <= DEFAULT_PAGE_SIZE:
            raise ValueError
    except ValueError:
        raise HTTPException(422, '页码或每页条数无效') from None
    rows = query(filters, limit=size + 1, offset=(page - 1) * size)
    return {'items': rows[:size], 'has_more': len(rows) > size}


def _csv_cell(value):
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    # CSV 引号只保护分隔符，文本前缀才阻止表格软件执行公式。
    if isinstance(value, str):
        prefix = normalize('NFKC', value).lstrip(' \ufeff')
        if prefix.startswith(('\t', '\r', '\n')) or prefix.lstrip().startswith(('=', '+', '-', '@')):
            return "'" + value
    return value


def export_response(request: Request, kind, query, columns):
    """下载 query 返回的全部脱敏记录；columns 定义 CSV 列，格式无效返回 HTTP 422，存储失败透传。"""
    format_ = request.query_params.get('format', 'json')
    if format_ not in ('csv', 'json'):
        raise HTTPException(422, '导出格式必须为 CSV 或 JSON')
    records = query(request.query_params, limit=None, offset=0)
    if format_ == 'csv':
        buffer = io.StringIO(newline='')
        writer = csv.writer(buffer)
        writer.writerow(columns)
        for row in records:
            writer.writerow(_csv_cell(row.get(key)) for key in columns)
        content, media = '﻿' + buffer.getvalue(), 'text/csv; charset=utf-8'
    else:
        content, media = json.dumps(records, ensure_ascii=False, indent=2), 'application/json'
    store = request.app.state.store
    with store.transaction() as db:
        # 审计保留操作范围和结果，不写入可能含敏感信息的搜索词。
        store.audit(db, request.state.actor, 'records.export',
                    details={'kind': kind, 'format': format_, 'count': len(records)})
    return Response(content, media_type=media, headers={
        'Content-Disposition': f'attachment; filename="{kind}.{format_}"', 'Cache-Control': 'no-store',
    })
