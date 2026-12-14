#!/bin/sh
# 在仓库根目录执行 sh tests/offline.sh [导出的镜像.tar]。独立项目保留现场，绝不挂生产数据。
set -eu
umask 077
export GATEWAY_DIR=$(mktemp -d)
# 外置代码不能经 /runtime 的可写挂载再次暴露。
export GATEWAY_ADAPTERS=$(mktemp -d)
export GATEWAY_USER="$(id -u):$(id -g)"
export COMPOSE_PROJECT_NAME="gateway-test-$$"
printf '测试目录 %s，项目 %s\n' "$GATEWAY_DIR" "$COMPOSE_PROJECT_NAME"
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
trap 'compose stop' EXIT
for stage in first installed recreate; do
    if [ "$stage" = installed ]; then
        cp -R examples/sources "$GATEWAY_ADAPTERS/"
    fi
    compose up --no-build --pull never --force-recreate --wait --wait-timeout 45
    test "$(docker inspect -f '{{.HostConfig.NetworkMode}}' "$(compose ps -q gateway)")" = none
    test "$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/adapters"}}{{.RW}}{{end}}{{end}}' "$(compose ps -q gateway)")" = false
    compose exec -T gateway python - "$stage" < tests/offline_probe.py
    test -s "$GATEWAY_DIR/config/gateway.yaml"
    test -s "$GATEWAY_DIR/data/gateway.sqlite3"
    test -s "$GATEWAY_DIR/logs/system.log"
    test ! -s "$GATEWAY_DIR/credentials/bootstrap"
done
printf '断网初始化、重建、重新登录和持久化通过\n'
