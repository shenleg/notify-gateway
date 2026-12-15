"""单进程出站处理器；唤醒只用于降低延迟，待发工作的事实来源始终是 SQLite。"""

from contextlib import asynccontextmanager
from threading import Event, Thread

from fastapi import FastAPI

from . import channels, deliveries, events
from .store import Store


def process_pending(store: Store, wake: Event) -> None:
    """在响应后结算 store 中的待处理事件，再通知 wake；无返回值，事务失败透传。"""
    events.process_pending(store)
    wake.set()


def _run(store: Store, wake: Event, stop: Event) -> None:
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
        result = channels.send_once(store, **task)
        with store.transaction() as db:
            deliveries.finish(db, task['delivery_id'], result, store)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """为 app 恢复待处理事件并托管发送线程；不返回资源，启动存储错误透传。"""
    store = app.state.store
    wake = app.state.wake = Event()
    stop = Event()
    events.process_pending(store)
    thread = Thread(target=_run, args=(store, wake, stop), name='delivery')
    thread.start()
    try:
        yield
    finally:
        stop.set()
        wake.set()
        thread.join()
