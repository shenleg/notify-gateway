"""用独立宿主目录和真实 HTTP 端口运行网关，允许同一目录跨进程重启。"""

import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest


@pytest.fixture
def serve(tmp_path: Path):
    """返回可重复启动的网关上下文，复用 tmp_path；启动失败直接暴露进程错误。"""
    @contextmanager
    def start():
        """启动独立进程，提供客户端；初始化失败或超时抛出 RuntimeError。"""
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
            proc = subprocess.Popen(
                [sys.executable, '-m', 'uvicorn', 'gateway.app:create_app', '--factory',
                 '--fd', str(sock.fileno()), '--no-access-log'],
                pass_fds=(sock.fileno(),), env={**os.environ, 'GATEWAY_HOME': str(tmp_path)},
            )
        try:
            with httpx.Client(base_url=f'http://127.0.0.1:{port}', trust_env=False) as client:
                deadline = time.monotonic() + 10  # 允许低速构建机冷启动
                while proc.poll() is None and time.monotonic() < deadline:
                    try:
                        if client.get('/health/live').is_success:
                            break
                    except httpx.ConnectError:
                        pass
                    time.sleep(0.05)
                else:
                    raise RuntimeError(f'网关未启动，退出码：{proc.poll()}')
                yield client
        finally:
            proc.terminate()
            proc.wait(timeout=10)

    return start
