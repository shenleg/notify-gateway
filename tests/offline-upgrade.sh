#!/bin/sh
# 用专用测试镜像与临时目录验收 save/load 和断网升级；退出时仅停止本次容器，保留现场。
set -eu
umask 077
cd "$(dirname "$0")/.."

if [ "$#" -ne 2 ] || [ "$1" = "$2" ]; then
    printf '用法：sh tests/offline-upgrade.sh 旧测试镜像:标签 新测试镜像:标签\n' >&2
    exit 2
fi
old=$1
new=$2
inspect() {
    docker image inspect --format "$2" "$1"
}
old_id=$(inspect "$old" '{{.Id}}')
new_id=$(inspect "$new" '{{.Id}}')
revision='{{index .Config.Labels "org.opencontainers.image.revision"}}'
old_rev=$(inspect "$old" "$revision")
new_rev=$(inspect "$new" "$revision")
layers='{{json .RootFS.Layers}}'
for rev in "$old_rev" "$new_rev"; do
    printf '%s\n' "$rev" | grep -Eq '^[0-9a-f]{40}$'
done
if [ "$old_id" = "$new_id" ] || [ "$old_rev" = "$new_rev" ] || \
   [ "$(inspect "$old" "$layers")" = "$(inspect "$new" "$layers")" ]; then
    printf '升级验收需要来自不同源码提交且具有不同文件系统层的两份镜像\n' >&2
    exit 2
fi

root=$(mktemp -d)
base="upgrade30-$(basename "$root" | tr '[:upper:]._ ' '[:lower:]---')"
mkdir "$root/blank" "$root/upgraded" "$root/adapters"
export GATEWAY_USER="$(id -u):$(id -g)" GATEWAY_ADAPTERS="$root/adapters"
printf '验收目录：%s；Compose 项目前缀：%s\n' "$root" "$base"
printf '旧版 %s %s %s\n新版 %s %s %s\n' "$old" "$old_rev" "$old_id" "$new" "$new_rev" "$new_id"
for stage in old new; do
    case "$stage" in
        old) image=$old; id=$old_id; rev=$old_rev ;;
        new) image=$new; id=$new_id; rev=$new_rev ;;
    esac
    docker image save -o "$root/$stage.tar" "$image"
    sha256sum "$root/$stage.tar"
    docker image load -i "$root/$stage.tar"
    test "$(inspect "$image" '{{.Id}}')" = "$id"
    test "$(inspect "$image" "$revision")" = "$rev"
done

compose() {
    docker compose -p "$project" -f compose.yaml -f tests/offline.yaml "$@"
}
start() {
    project="$base-$1"
    export TEST_IMAGE="$2" GATEWAY_DIR="$root/$3"
    compose up --no-build --pull never --wait --wait-timeout 45
    container=$(compose ps -q gateway)
    test "$(docker inspect -f '{{.Image}}' "$container")" = "$4"
    test "$(docker inspect -f '{{.HostConfig.NetworkMode}}' "$container")" = none
    test "$(docker inspect -f '{{len .HostConfig.PortBindings}}' "$container")" = 0
    printf '运行容器 %s：%s（network=none，无端口映射）\n' "$container" "$4"
}
probe() {
    compose exec -T gateway python - "$1" < tests/offline_upgrade_probe.py
}
project=''
trap 'if [ -n "$project" ]; then compose stop; fi' EXIT
start blank "$new" blank "$new_id"
probe blank
compose stop
start old "$old" upgraded "$old_id"
probe seed
compose stop
# 换项目启动可保留旧容器取证；只复用旧 runtime，绝不让两版同时访问它。
start new "$new" upgraded "$new_id"
probe upgrade
printf '空白启动和跨镜像升级通过；保留验证产物：%s\n' "$root"
