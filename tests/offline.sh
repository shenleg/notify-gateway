#!/bin/sh
# 在仓库根目录执行 sh tests/offline.sh [导出的镜像.tar]。独立项目保留现场，绝不挂生产数据。
set -eu
umask 077
export GATEWAY_DIR=$(mktemp -d)
# 外置代码不能经 /runtime 的可写挂载再次暴露。
export GATEWAY_ADAPTERS=$(mktemp -d)
export GATEWAY_USER="$(id -u):$(id -g)"
project="gateway-test-$$"
export COMPOSE_PROJECT_NAME="$project-first"
printf '测试目录 %s，项目名前缀 %s\n' "$GATEWAY_DIR" "$project"
# 并行验收使用独立镜像标签，避免覆盖其他工作树的本地镜像。
export TEST_IMAGE="${TEST_IMAGE:-notify-gateway:local}"
if [ "$#" -eq 0 ]; then
    docker build -t "$TEST_IMAGE" .
    docker save -o "$GATEWAY_DIR/image.tar" "$TEST_IMAGE"
    set -- "$GATEWAY_DIR/image.tar"
fi
docker load -i "$1"
# 仅对本次生成的隔离项目运行命令；返回 Compose 的退出状态。
compose() {
    docker compose -f compose.yaml -f tests/offline.yaml "$@"
}
# 即使失败也还原测试挂载并停止容器，保留各阶段容器供排查。
finish() {
    if [ -d "$GATEWAY_DIR/data.offline" ]; then
        mv "$GATEWAY_DIR/data.offline" "$GATEWAY_DIR/data"
    fi
    compose stop
}
trap finish EXIT
for stage in first installed recreate; do
    export COMPOSE_PROJECT_NAME="$project-$stage"
    if [ "$stage" = installed ]; then
        cp -R examples/sources "$GATEWAY_ADAPTERS/"
        mkdir -p "$GATEWAY_ADAPTERS/sources/jenkins-conflict"
        cp examples/sources/build/adapter.py "$GATEWAY_ADAPTERS/sources/jenkins-conflict/adapter.py"
        sed 's/"id": "build"/"id": "jenkins-notification"/' \
            examples/sources/build/manifest.json > "$GATEWAY_ADAPTERS/sources/jenkins-conflict/manifest.json"
    fi
    compose up --no-build --pull never --wait --wait-timeout 45
    test "$(docker inspect -f '{{.HostConfig.NetworkMode}}' "$(compose ps -q gateway)")" = none
    test "$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/adapters"}}{{.RW}}{{end}}{{end}}' "$(compose ps -q gateway)")" = false
    compose exec -T gateway python - "$stage" < tests/offline_probe.py
    test -s "$GATEWAY_DIR/config/gateway.yaml"
    test -s "$GATEWAY_DIR/data/gateway.sqlite3"
    test -s "$GATEWAY_DIR/logs/system.log"
    test ! -s "$GATEWAY_DIR/credentials/bootstrap"
    test "$(docker inspect -f '{{.State.Health.Status}}' "$(compose ps -q gateway)")" = healthy
    if [ "$stage" != recreate ]; then
        compose stop
    fi
done
# 等完整的容器探针周期，不仅检查 HTTP；存活仍为 200，证明容器实际检查的是就绪。
mv "$GATEWAY_DIR/data" "$GATEWAY_DIR/data.offline"
container=$(compose ps -q gateway)
remaining=75  # 默认 15s 周期、3 次连续失败；上限给慢机器留余量。
until [ "$(docker inspect -f '{{.State.Health.Status}}' "$container")" = unhealthy ]; do
    test "$remaining" -gt 0
    sleep 1
    remaining=$((remaining - 1))
done
compose exec -T gateway python - <<'PY'
from urllib.error import HTTPError
from urllib.request import urlopen

origin = 'http://127.0.0.1:8080'
assert urlopen(origin + '/health/live', timeout=3).status == 200
try:
    urlopen(origin + '/health/ready', timeout=3)
except HTTPError as error:
    assert error.code == 503
else:
    raise AssertionError('挂载丢失时不能就绪')
PY
printf '断网初始化、重建、重新登录、持久化和容器就绪探针通过\n'
