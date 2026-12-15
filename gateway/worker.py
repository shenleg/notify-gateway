"""单进程出站处理器；唤醒只用于降低延迟，待发工作的事实来源始终是 SQLite。"""

from contextlib import asynccontextmanager
from threading import Event, Thread

from fastapi import FastAPI

from . import channels, deliveries, events, external_channels, retention
from .store import Store


def process_pending(store: Store, wake: Event) -> None:
    """在响应后结算 store 中的待处理事件，再通知 wake；无返回值，事务失败透传。"""
    events.process_pending(store)
    wake.set()


def _run(store: Store, wake: Event, stop: Event, adapters: external_channels.Registry) -> None:
    while not stop.is_set():
        # 先清信号再查库，避免在等待与清除之间丢掉恢复唤醒。
        wake.clear()
        if stop.is_set():
            break
        with store.transaction() as db:
            task, delay = deliveries.claim(db)
        if task is None:
            # 新工作和停止都能提前打断退避；无定时任务时一直等到唤醒。
            wake.wait(delay)
            continue
        # 网络请求不能持有数据库写锁，否则慢接收端会阻塞新事件的确认。
        result = channels.send_once(store, adapters, **task)
        with store.transaction() as db:
            deliveries.finish(db, task['delivery_id'], result, store)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """为 app 恢复待处理事件并托管投递和维护线程；不返回资源，启动存储错误透传。"""
    store = app.state.store
    wake = app.state.wake = Event()
    stop = Event()
    events.process_pending(store)
    delivery_thread = Thread(target=_run, args=(store, wake, stop, app.state.channel_adapters), name='delivery')
    app.state.processor = delivery_thread
    # 留存不依赖投递唤醒；慢接收端或长期空闲都不能阻塞定期维护。
    retention_thread = Thread(target=retention.run, args=(store, stop), name='retention')
    delivery_thread.start()
    retention_thread.start()
    try:
        yield
    finally:
        stop.set()
        wake.set()
        delivery_thread.join()
        retention_thread.join()
