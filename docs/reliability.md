# 0.3.1：可靠采集、可解释分析和维护

本版本整合原未发布的 0.4.0rc1 候选功能，按连续 patch 版本发布为 0.3.1。运行时版本、源码版本和正式发布各自独立。

## 采集与计量

默认 `--controller auto`，依次探测当前 UID 的系统服务 socket、用户临时目录和旧 `/tmp/verge` 路径；已连通地址优先重用，失败后重新发现。明确指定的 HTTP/socket 地址永不自动切换目标。不会扫描其他用户的目录，也不会修改 Clash 路由。

采样事务同时保存字节增量、日/小时汇总、最近尝试和成功时间、分钟覆盖、内核总计数对照。零连接的成功采样也产生心跳。连续失败仅保存错误类别，连接/断连/基线重置记录为事件。重试采用有上限的退避。

同一数据库的常驻采样、迁移和维护互斥。旧版 0.3.0 不认识新锁，因此从旧版本升级前必须停止旧采样服务；安装器的 `--load` 会在迁移前停止这两个服务。

中断、负计数重置、控制接口身份改变、时钟倒退或超过 `max(5 秒, 3 × interval)` 的采样间隔都会重建基线。不会将休眠期间的累计流量记入唤醒分钟。初次看到连接时默认仅建基线；只有内核开始时间证明其是在连续成功采样区间新建，才计入初始字节。

**不可消除的轮询边界**：两个采样点之间建立并消失的短连接，以及在最后一次采样后立刻关闭的尾部流量仍可能漏计。内核总计数差额在可比较区间内报告这一缺口；它不能把漏计流量可靠归回应用。不要把可观察长连接的测试精度承诺给所有连接。

## 覆盖率与历史兼容

数据库 schema v2 使用 `PRAGMA user_version`，迁移在事务中追加表和索引，并从仍保留的原始明细生成小时汇总；原始明细与日汇总不重写。拒绝写入更高版本 schema。

- 心跳按分钟聚合，成功采样之间的有界间隔才算覆盖；失败、初次启动和断档不算。
- 历史没有心跳的日期显示 unknown，不补造历史状态，不把缺失画成零流量。
- 已结束日期至少 99% 覆盖才标记 complete；当天永远标记 partial。覆盖率采用本机记录日期的 24 小时日口径；跨时区/DST 的日期不能用于严格在线时长证明。
- 健康取决于最近成功心跳和最后一次尝试结果，进程存活不代表健康。
- policy v3 在分析窗口或基线覆盖不完整时降低案例置信度，将 critical 降为 warning。没有规则命中且覆盖未知时返回 insufficient_data。
- v2 case ID 不按 v3 静默重解释，须重新 audit 获取新 ID。

## 分析与导出

```sh
python -m clash_verge_monitor explore --database data/ledger.sqlite \
  --start 2026-08-22 --end 2026-08-22 --process codex --by minute --pretty
python -m clash_verge_monitor explore --database data/ledger.sqlite \
  --start 2026-08-22 --end 2026-08-22 --by route --pretty
python -m clash_verge_monitor web --database data/ledger.sqlite --port 8765
```

支持应用、域名、线路类型、小时、分钟、连接、规则、代理链。过滤参数为精确匹配；日期范围最多 367 天。应用/域名可点击进入分钟分布。网页每页 100 组，支持上一页/下一页及总量、上传、下载、时间排序，CSV 导出当前页；CLI 可指定 `--limit`（最大 1000）、`--offset` 和 `--sort`。响应包含 `total_groups` 和 `truncated`。

小时汇总保留应用、域名和代理/DIRECT/未知线路维度。分钟、连接、规则、链路仍依赖原始明细；`retained_detail` 对照日汇总报告明细是否已缺失，不能把部分明细误当完整历史。现有日级 `today`/`export` 可读取所有保留的日汇总。

网页仅监听 loopback，校验 Host/Origin，拒绝写请求，设置 no-store/CSP，并转义记录内容与 CSV 公式。页面及 `/api/explore`、`/api/audit`、`/api/evidence` 都只读。

## 保留与备份恢复

### 采样器自动轮转

默认保留本机日历的前 14 天和当天。12 月 19 日清理 12 月 5 日零点之前的原始明细，12 月 20 日保留 12 月 6 日起的明细。进程、主机日汇总和小时汇总永久保留。自动轮转不动心跳、事件、归属统计或空间记录。明细关联的中转路径随明细一起删除。

`run`、`install-service` 和 Skill 的 `bootstrap.py install` 均支持 `--raw-days N`，可选 1 至 3650 的整数。安装器未收到参数时沿用安装清单中的 `raw_days`，首次默认 14。缩短期限前先备份，之后调长天数无法恢复旧明细。

采样器在启动和跨日后的首次成功采样提交后检查过期记录。它持有原有的单写入锁，另开短事务，每次成功采样最多清理 4,096 行，处理完后当天不再扫描。采样暂停期间不会清理，恢复后分批追上。SQLite 清理错误单独记录，一分钟后随成功采样重试。无需额外定时任务，清出的页供后续写入复用，不自动执行 VACUUM。schema v2 的可选表 `raw_retention` 记录最近一次轮转使用的天数，供只读界面和 `accounting.storage.raw_days` 展示。

### 手动维护与备份

以下 TOML 只控制单次手动维护。手动命令未指定 `raw_days` 时优先采用账本最近记录的轮转天数，否则默认 14。手动维护还可清理心跳和事件。

```sh
python -m clash_verge_monitor backup --database data/ledger.sqlite --output backups/ledger.sqlite
python -m clash_verge_monitor restore --database backups/ledger.sqlite --output data/restored.sqlite
# 审阅后添加 --apply；只能恢复到不存在的新路径，永不替换活跃数据库。
python -m clash_verge_monitor retention --database data/ledger.sqlite --config retention.toml
# 审阅本次手动维护计划后添加 --apply。
```

配置示例：

```toml
[retention]
raw_days = 14
heartbeat_days = 90
event_days = 90
compact = false
```

保留小时与每日汇总。删除心跳后，旧日期覆盖变成未知。备份使用 SQLite backup API 获取一致性快照、校验完整性，再以不覆盖方式发布为权限 0600 的文件。备份文件包含本机联网元数据，按私有数据保存。

## 安装、升级和回滚

使用 Skill 的 `bootstrap.py install --dry-run --source <源码>` 查看计划。源码通过验证后，显式 `--load` 才切换后台服务；未指定 `--load` 不重启服务。

新运行时目录包含版本和源码摘要，同一版本不同源码不会覆盖正在运行的目录。更新保存安装清单及两个 plist 的 checkpoint；只有旧数据库低于 schema v2 时才创建迁移前备份；`--load` 停止旧服务后检查 schema，再切换新版。schema v2 迁移本身不会重建或清理历史，启动采样后按配置轮转原始明细。若迁移或加载失败，会返回失败；不得将此状态当成上线成功，使用 checkpoint 恢复或解决错误后重试。

```sh
python .agents/skills/clash-verge-monitor/scripts/bootstrap.py rollback \
  --checkpoint '<app-root>/backups/checkpoint-....json'
```

默认仅预览；`--apply --load` 才恢复并加载服务。旧 0.3.0 不支持 schema v2，回滚到旧版必须先把升级前备份恢复到新路径，再通过 `--database` 指定；不会降级或覆盖新账本。回滚可能不包含升级之后的新记录，两份数据库均应保留。

## 验证入口

```sh
PYTHONPATH=src python -m unittest discover -s tests -v
PYTHONPATH=src python scripts/verify_live_meter.py --database data/qa/new-live.sqlite
```

第二条需要本机 Clash 运行，只向 loopback 服务收发已知大小数据，经现有 mixed port。它不修改 Clash、正式数据库或正式服务。默认 7897，可传 `--proxy-port`。测试显式保留可观察传输尾部，短连接漏计由另外的内核差额回归覆盖。

## 候选版本的路径证据和归因

可选参数 `run --profile` 读取与控制器配套的 JSON 或 YAML，本机 YAML 需要采样解释器能导入 PyYAML。只在采样时记录静态节点的 dialer-proxy 关系。解析失败、无对应关系、循环或超过八个节点时，相应路径无证据，正常统计字节。拓扑指纹只含节点名和中转引用。已有连接可能跨越配置切换，不能从采样时文件证明连接建立时的路径。

首次记录中转证据时在 schema v2 增加可选 delta_paths 扩展表，与流量明细同事务写入，删除明细时触发同步删除。历史数据不回填。按 path 分组区分内核上报链和配置路径，按 attribution 分组可结合 process=unknown 分析目标、协议和接入类型。策略 v4 保留未知字节量及占比诊断，排除以 unknown 为应用的误报，旧案例需重新审计。

## 核对、存储与资源保护

- Web 的「采集与存储」、CLI 的 `accounting --start YYYY-MM-DD --end YYYY-MM-DD` 和本机只读 API 共用全线路口径。时间覆盖、进程识别率、可比计数差额分别计算。可比区间的内核字节减去同期连接增量，保留负数，没有对照显示未知。未知进程是已记录流量的一部分。
- 新采样按内核元数据、可见套接字、连接缓存、未知来源汇总，历史来源不反推。非本机 HTTP 控制器不使用本机套接字。连接身份变化、计数回退会清除旧进程缓存。未知流量可以下钻到域名、传输协议、接入类型。来源统计和数据库页数按日追加在 schema v2 的兼容表中。只读查询旧库不会建表。
- 从 0.3.6 开始，采样间隔至少 1 秒。Unix 和 HTTP 控制器均限制单次响应体为 8 MiB，超限或长度不符会拒收，不将部分数据计为成功。失败沿用原有退避和覆盖记录。
- 明细预算默认 4096 MiB。用 `--raw-budget-mib N` 设置正整数 MiB。Skill 升级保留指定值，传 0 恢复默认。按整库分配空间减 SQLite 可复用页计算。达到预算时只存汇总，单批写入后越界则撤回该批明细及关联路径。历史明细不因容量保护被删除。汇总、索引、日志和临时空间仍会增长，预算不是整个文件的硬上限。
- 账本所在卷可用空间低于 4 GiB 时继续记录小时、每日、来源汇总和心跳。低于 1 GiB 或读取空间失败时，暂停采样和账本写入，按最大退避间隔在本地复查。恢复时重新建立基线，不跨断档补算。默认 30 秒，磁盘检查不会发起网络请求。
- `detail_omissions` 按本地日期和原因汇总省略条数及字节，旧库只保留原有口径。`summary_only_bytes` 仅表示已进入汇总的流量，不能补回连接级证据。暂停采样的时间不计入有效覆盖。采样器启动或写入时检查本地剩余量，其他程序的并发写入仍可能造成空间不足。
- 网页按账本最近记录的保留天数只读预览，旧库没有轮转记录时按 14 天预览。CLI retention 支持 TOML，maintenance 可用指定日期。预览在首尾各抽至多 128 条不重复的行，给出文本规模估算，未计索引和页开销。若需按表和索引统计，可显式运行 accounting --breakdown，可能遍历大库。手动删除和压缩仍需明确 --apply，备份须置于新路径。按 [SQLite VACUUM 说明](https://www.sqlite.org/lang_vacuum.html#how_vacuum_works) 在任何压缩清理前保守要求预留两倍已分配空间。该检查无法保证执行过程中磁盘空间不被其他程序占用。
