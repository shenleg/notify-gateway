# 离线安装与镜像升级

离线交付为镜像归档、归档 SHA-256、镜像 ID、完整源码提交号、目标平台和配套的 `compose.yaml`。**更换为旧镜像不等于回退**：新版启动可能修改 SQLite；不能把旧镜像直接指向已经被新版打开过的运行目录。

## 构建与核对镜像

在联网的构建机上，从两份固定提交分别构建。以下是 #30 的旧版和首期候选示例。每次交付使用独立标签，不覆盖 `notify-gateway:local`；旧版归档同样保留。

```sh
old=d4352e334f7dbc94ee4a9b3946a8498b02529490
new=dd83ce6c02f6bd231e0d1acf9fc03dd946641b8d
staging=$(mktemp -d)
for rev in "$old" "$new"; do
  (set -eu
   tag="notify-gateway:git-$rev"
   mkdir "$staging/$rev"
   git archive --output="$staging/$rev.source.tar" "$rev"
   tar -xf "$staging/$rev.source.tar" -C "$staging/$rev"
   docker build --label "org.opencontainers.image.revision=$rev" -t "$tag" "$staging/$rev"
   docker image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}} {{index .Config.Labels "org.opencontainers.image.revision"}}' "$tag"
   docker image save -o "$staging/$rev.image.tar" "$tag"
   (cd "$staging" && sha256sum "$rev.image.tar" > "$rev.image.tar.sha256")
  ) || break
done
```

在离线主机上，从可信渠道获得核对值。在归档所在目录先运行 `sha256sum -c "$rev.image.tar.sha256"`，再运行 `docker image load -i "$rev.image.tar"`。用上述 `docker image inspect` 核对完整镜像 ID、源码标签、OS/架构，不只看 tag。只有所有核对项一致才启动。SHA-256 与标签不能替代可信交付渠道对来源的确认。

## 启动和检查

在当前实例 Compose 目录准备一份单独的 `compose.release.yaml`，只覆盖网关镜像，不覆盖挂载或端口，以便在整个维护窗口保留原运行参数：

```yaml
services:
  gateway:
    image: "${RELEASE_IMAGE:?请设置已导入的完整镜像标签}"
    pull_policy: never
```

以下命令在原 Compose 目录执行；升级时使用该实例**原有的**项目名及 `GATEWAY_DIR`、`GATEWAY_ADAPTERS`、`GATEWAY_USER` 等参数。首次安装选择独立项目名和新的运行目录，按约定准备持久化目录权限。若原实例还有其他覆盖文件，按原顺序保留，最后追加发布覆盖。不要让新旧两个进程共用同一运行目录。

```sh
export RELEASE_IMAGE="notify-gateway:git-$rev"
docker compose -p "$project" -f compose.yaml -f compose.release.yaml config
# 确认运行目录、Adapter 只读挂载、端口及 image 后再启动。
docker compose -p "$project" -f compose.yaml -f compose.release.yaml up --no-build --pull never -d --wait gateway
cid=$(docker compose -p "$project" -f compose.yaml -f compose.release.yaml ps -q gateway)
docker inspect --format '{{.Image}} {{.State.Health.Status}}' "$cid"
```

- **空白安装**：核对容器镜像 ID、`/health/live` 和新版 `/health/ready`。打开首页，确认本地 JS/CSS 可以加载；用运行目录 `credentials/bootstrap` 完成一次性初始化，登录确认无事件及投递任务。不要复制原实例的凭据给空白安装。
- **升级前**：在旧版后台选择**全局暂停投递**，不要选择关闭通知。暂停不撤回在途请求；等待在途任务结算。停止入口流量，确认事件已接收或由来源保留待重送；记录生效配置版本、历史版本、积压和已成功任务的投递标识、地址、正文及接收端计数。优雅停止旧容器。趁网关已停，制作一份完整运行目录的冷副本或文件系统快照，保留原目录结构、所有者及权限，记录旧镜像 ID；外置 Adapter 目录及版本单独保留。复制包含凭据，应采用与原目录同级的访问控制，不向外传输。
- **升级后，仍隔离入口并保持暂停**：用原配置和同一运行目录替换镜像；核对运行镜像 ID、就绪响应（`config` 应为 `ok`，不是 `fallback`）及本地页面资源。用原管理员账号登录，核对表单、有效配置和历史、操作日志、事件记录、已成功尝试和积压快照。确认全局暂停仍在、积压未发送、成功任务及接收端计数未增加。
- **恢复**：经后台恢复投递，核对原投递标识、原地址与原正文被继续使用，已成功任务没有新增尝试或重复到达。确认符合预期后再恢复入口。若此前存在结果未知的请求，按投递标识与接收端对账；不能以没有成功记录认定对方没收到。

从仍使用 `push_rule` 的版本升级时，新版会把已配置的主分支推送转换为第一条普通路由规则，保留规则标识、原匹配条件、渠道、模板和启停状态；以前没有配置的实例不会新增规则。转换会更新有效 YAML 并追加一个配置版本，旧快照仍可查看。管理员可在「通知规则」中调整新列表的顺序；直接调用旧专用管理接口的脚本需改用 `/api/admin/rules`。

## 不兼容时恢复

1. 保持入口隔离，不解除暂停；记录新版镜像 ID、启动日志与就绪/配置错误，停止新版。保留新版触碰过的目录用于排查，不在其中启动旧镜像，也不单独替换 SQLite 或凭据。
2. 若**新版尚未收流量或发送**，将升级前的完整冷副本恢复到一个新目录。用原版本的 Adapter、原权限和已核对的旧镜像 ID 启动；将 `GATEWAY_DIR` 指向恢复后的完整目录。确认原登录、配置历史、暂停及投递快照一致，确认接收端计数无变化，再有控制地恢复投递与入口。
3. 若**新版已接收或发送过**，切点之后的进度不在冷副本内；恢复旧副本会丢失这段进度，也可能重发已成功任务。保留两份数据，先按追踪 ID 和投递标识与来源/接收端对账，再决定补录、重送或继续用新版修复。若用应用快照做受控恢复，见 [一致性备份与受控恢复](backup-restore.md)：它和直接换镜像不同，未完成任务需逐项核对，不自动放行。

## 复现 #30

在源码仓库执行，参数必须是两份专用测试镜像，带对应的 `org.opencontainers.image.revision` 标签：

```sh
sh tests/offline-upgrade.sh "notify-gateway:git-$old" "notify-gateway:git-$new"
```

脚本使用三个独立 Compose 项目和临时运行目录，`network_mode: none`、无宿主机端口映射，只访问容器内回环。它在本地 Docker 引擎实际 `save` / `load` 两份归档并比对镜像 ID 和源码标签。空白路径检查资源与初始化；升级路径用旧版管理 API 建立成功历史与暂停积压，停止旧版后用新镜像重挂同一目录，比较配置/历史、事件、任务及回环收件流水。退出仅停止测试容器，保留日志、归档与合成测试夹具。不要将真实数据或凭据输入该脚本。
