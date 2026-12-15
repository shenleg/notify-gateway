"""从 SQLite 持续拾取待处理事件与投递任务；进程内信号只用于缩短等待。"""

import sqlite3
from contextlib import asynccontextmanager
from threading import Event, Thread

from fastapi import FastAPI

from gateway.delivery import channels, deliveries, external_channels
from gateway.records import logs, retention
from gateway.runtime.store import Store
from . import events

# 即使没有唤醒，也要重新扫描数据库；故障时用同一间隔退避，避免空转。
_POLL_SECONDS = 1


def _plan(store: Store, wake: Event, delivery_wake: Event, stop: Event) -> None:
    while not stop.is_set():
        wake.clear()
        try:
            progressed, failed = events.process_pending(store, stopping=stop.is_set)
        except sqlite3.Error:
            progressed, failed = False, True
        if progressed:
            delivery_wake.set()
        if failed:
            # 已确认的事件仍在队列中；异常正文可能含业务数据，不写入日志。
            logs.report_worker_error(store.home, '事件规划未完成，将重试')
            stop.wait(_POLL_SECONDS)
        elif not stop.is_set():
            wake.wait(_POLL_SECONDS)


def _run(store: Store, wake: Event, stop: Event, adapters: external_channels.Registry) -> None:
    task = result = None
    while not stop.is_set():
        # 先清信号再查库，避免在等待与清除之间丢掉恢复唤醒。
        wake.clear()
        if stop.is_set():
            break
        try:
            if task is None:
                with store.transaction() as db:
                    claimed, delay = deliveries.claim(db)
                # 领取事务必须已经提交，否则不能向接收端发出请求。
                task = claimed
                if task is None:
                    wake.wait(_POLL_SECONDS if delay is None else min(delay, _POLL_SECONDS))
                    continue
            if result is None:
                # 网络请求不能持有数据库写锁，也不能阻塞事件规划。
                result = channels.send_once(store, adapters, **task)
            with store.transaction() as db:
                deliveries.finish(db, task['delivery_id'], result, store)
        except sqlite3.Error:
            # 若发送已完成但结算失败，只重试写入结果，不重复发请求或领取任务。
            logs.report_worker_error(store.home, '投递队列存储暂不可用，将重试')
            stop.wait(_POLL_SECONDS)
        else:
            task = result = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """在 app 生命周期内运行规划、投递和维护线程，退出时等待线程停止；不产出资源。"""
    store = app.state.store
    wake = app.state.wake = Event()
    event_wake = app.state.event_wake = Event()
    stop = Event()
    planning_thread = Thread(target=_plan, args=(store, event_wake, wake, stop), name='planning')
    delivery_thread = Thread(target=_run, args=(store, wake, stop, app.state.channel_adapters), name='delivery')
    app.state.planner = planning_thread
    app.state.processor = delivery_thread
    # 留存不依赖投递唤醒；慢接收端或长期空闲都不能阻塞定期维护。
    retention_thread = Thread(target=retention.run, args=(store, stop), name='retention')
    threads = (planning_thread, delivery_thread, retention_thread)
    for thread in threads:
        thread.start()
    try:
        yield
    finally:
        stop.set()
        wake.set()
        event_wake.set()
        for thread in threads:
            thread.join()
