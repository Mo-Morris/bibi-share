# Dynamo 演示监控

[返回第 1 期：先把监控跑起来](../../README.md#2-先把监控跑起来) · [系列目录](../../../README.md)

这套看板围绕实验提问组织：请求去了哪里、复用了多少缓存、等待多久、单位时间生成多少 token，以及副本何时就绪。负载由各期 `demo/` 下的脚本触发（例如第 3 期的 `kv-cache-test.py`、第 4 期的 `pd-load.py`），数据来自正在运行的服务与 Kubernetes。

本次分享使用 Mocker 模拟 vLLM，演示时选择 `mocker-*` 实例。看板中的真实 vLLM / NIXL 指标用于补充讲解，供后续自行验证时查看。

## 安装与打开

在 `02-模型与推理服务/dynamo/01-environment-setup` 目录执行。先确认 `kubectl` 指向练习集群，并有默认 StorageClass。**这套监控可以先于 Dynamo Operator 和实验实例启动**；Prometheus 使用 2 GiB PVC，保留期限设为 7 天、存储大小限制设为 1500 MB，达到限制时更早的数据会被清理。

在第 1 期的**终端 A**创建命名空间、启动监控并等待就绪：

📄 本步配置：[kustomization.yaml](./kustomization.yaml)、[stack.yaml](./stack.yaml)、[prometheus.yml](./prometheus.yml)

```bash
kubectl create namespace dynamo-lab --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -k demo/observability
kubectl -n dynamo-lab rollout status deployment/dynamo-observe-prometheus --timeout=180s
kubectl -n dynamo-lab rollout status deployment/dynamo-observe-grafana --timeout=180s
kubectl -n dynamo-lab rollout status deployment/dynamo-observe-state --timeout=180s
```

```bash
kubectl -n dynamo-lab get deployment dynamo-observe-prometheus dynamo-observe-grafana dynamo-observe-state
kubectl -n dynamo-lab get pvc dynamo-observe-prometheus
```

三个 Deployment 应为 `1/1`，PVC 应为 `Bound`。在**终端 B**打开 Grafana 转发，并在整个实验期间保持运行：

```bash
kubectl -n dynamo-lab port-forward svc/dynamo-observe-grafana 3300:3000
```

打开 [Dynamo 实验观测](http://127.0.0.1:3300/d/dynamo-lab)。看板和数据源通过文件预置，采用匿名 Viewer，仅提供 ClusterIP 与本地端口转发。Grafana 配置在重建后重新载入；实验时序保存在 Prometheus 的 PVC 中。

Grafana 申请 256 MiB 内存、上限 1 GiB。2026-12-01 实跑时，原先 384 MiB 的上限在加载面板时触发了 `OOMKilled`，现已修正。若页面突然出现插件加载失败、端口转发退出，先检查 Grafana Pod 的重启记录，恢复就绪后重新转发；Prometheus 未重启且 PVC 保留时，历史实验数据仍可回放。

尚未部署 Dynamo 时，实验实例和业务指标为空属于正常现象。按第 1 期安装 Operator、按第 2 期启动 `mocker-agg` 后，刷新看板、选择 `mocker-agg`，确认“采集正常 / 全部目标”为 `2 / 2`，再开始发请求。双 Worker 聚合实例为 `3 / 3`；这个面板不计入 kube-state-metrics。

已有监控系统时，可复用 [dashboard.json](./dashboard.json)：导入前将其中的数据源 UID `dynamo-lab-prometheus` 替换为自己的 Prometheus UID，并保持下述目标标签与逐 Pod 采集规则。

## 再次开始实验或切换实例

监控安装一次后，各组实验共用同一套 Prometheus 和 Grafana。再次实验时，先用上面的 `get deployment` 命令确认三个组件均为 `1/1`，打开终端 B 的 Grafana 转发。若之前将监控副本缩到了 0，执行以下命令恢复，再运行上面的三条 `rollout status` 等待就绪：

```bash
kubectl -n dynamo-lab scale deployment/dynamo-observe-prometheus deployment/dynamo-observe-grafana deployment/dynamo-observe-state --replicas=1
```

若组件已经被删除，则重新执行安装步骤。保留 PVC 时原有 Prometheus 历史仍可读取；停止采集期间的实验不会被事后补录。

切换到另一组实验时按以下顺序操作：

1. 保持终端 B 的 Grafana 转发，在**终端 C**停止旧 Frontend 转发，再转发新的 Frontend 到本机 8000。
2. 在 Grafana 选择与 Frontend 一致的实例，确认采集正常，切回“最近 15 分钟”；首次采集正常后留约 10 秒实验前记录。
3. 在终端 A 运行本期脚本，`--deployment` 填写同一实例名。该参数只控制回放链接的筛选，实际请求目标由终端 C 的转发或脚本的 `--base-url` 决定。

例如终端 C 改为 KV 路由实例：

```bash
kubectl -n dynamo-lab port-forward svc/mocker-kv-frontend 8000:8000
```

Grafana 选择 `mocker-kv`，终端 A 在第 3 期目录执行：

```bash
python3 demo/kv-cache-test.py --deployment mocker-kv
```

Prometheus 从集群内直接采集，关闭浏览器或停止本机的 Frontend 转发都不会停止采集。若更新监控配置后 Grafana 更换了 Pod，旧的端口转发可能断开，在终端 B 重新执行 Grafana 的转发命令即可。

## 采集了什么

| 采集 job | 来源 | 用途 |
| --- | --- | --- |
| `dynamo-frontend` | 每个 Frontend Pod 的 `http` 端口，默认 8000 | HTTP 请求结果、输出 token、延迟分布、路由预计命中率、可用 Worker |
| `dynamo-worker` | 每个聚合 / Prefill / Decode Pod 的 `system` 端口，默认 9090 | 各 Pod 的 `generate` 请求计数、引擎队列、KV 占用；真机连接器指标 |
| `dynamo-planner` | Planner Pod 的 `planner-metrics` 端口 9085 | Planner 当前与目标副本、各引擎的负载观测 |
| `dynamo-kube-state-metrics` | 本套 kube-state-metrics 的 8080 端口 | Deployment 期望/就绪副本 |

[prometheus.yml](./prometheus.yml) 每 2 秒采集一次，给 Dynamo 样本附加 `dgd`（实例）、`pod`、`component`、`role` 与 `namespace` 标签。Pod 扩缩容与名字变化会自动发现。不能把一个负载均衡 Service 当成多个 Worker 的稳定采集目标，否则每次可能取到不同进程的计数器。

采集器只读取 `dynamo-lab` 中的 Pods 与 Deployments。已有 Dynamo Operator 1.7.0 会为前端和后端设置指标端口；第 7 期的 Planner 示例 `mocker-planner.yaml`显式保留健康探针所需的 `system: 9090`，并声明 `planner-metrics: 9085` 与 `metric_reporting_prometheus_port`。本目录没有改动 Dynamo 的路由或副本配置。

## 观察方法

每次先选择看板顶部的实例，再确认采集目标正常，保留约 10 秒实验前记录；开始负载后等曲线出现。脚本输出开始/结束时间和固定时间范围的回放链接，结束后等约 10 秒、让最后几次采集完成再打开。回放链接依赖本机端口转发与 Prometheus 数据仍在，不是公网分享链接。对照两组时把时间范围扩展到包含两轮的开始与结束；继续实时观察时再切回“最近 15 分钟”。

### 轮询、重复前缀与新前缀

以下命令在第 3 期目录执行。

1. 端口转发到 `mocker-agg`，运行 `python3 demo/kv-cache-test.py --deployment mocker-agg`。两条 Worker 请求曲线都上升，说明轮询将请求分散。
2. 切到 `mocker-kv`，运行 `python3 demo/kv-cache-test.py --deployment mocker-kv`。两个 Worker 空闲时，重复前缀通常集中到一个 Worker，其曲线上升；预计命中率随重复请求升高。
3. 保持 `mocker-kv`，运行 `python3 demo/kv-cache-test.py --fresh-prefix --deployment mocker-kv`。每条请求的开头改变，预计命中率应回落。

每轮默认 24 条请求、间隔 2 秒；本轮普通模式共享一个随机前缀，重新执行脚本会换新前缀。曲线展示的是这些独立 API 请求，不是客户端累积多轮聊天历史。

“累计处理请求”是进程计数器，**看本轮时间内哪条线增加**；水平线是保留下来的累计值。速率面板提供窗口内的活动情况。首次出现的计数器可能从 1 开始，`rate` 不会补出第一条样本之前的请求；需要严格计数时对照累计曲线与脚本发出的请求数。进程重启会重置计数器，`rate` 按每条序列处理重置后再汇总。

轮询模式不记录路由预计命中率，**No data 不等于命中率为 0**。路由自身的 `worker_id` 也不是推理 Worker ID；此看板按采集目标的 Pod 区分实际处理者。

### 延迟、吞吐与伸缩

运行第 4 期的 `prefill` / `decode` 负载，依次观察队列、TTFT、ITL、输出 token/s。对照实验保持并发数、输入长度、输出上限和持续时间一致。扩容后等待新 Pod 就绪，再重跑相同负载，比较稳定区间。

“Kubernetes 期望与就绪副本”连接决策与落地过程；Planner 实例还可以看其目标副本与负载观测。负载结束后继续留一段空闲时间，才能看到可能的缩容。目标不变也应保留结果，再从阈值、预算或瓶颈解释原因。

**Mocker 图表表示模拟计算与真实请求链路的观测值，不是 GPU 跑分。** 不预设扩容后吞吐翻倍，也不把较低的 TTFT 单独归因于 KV 缓存：需要请求分布与命中率的对照证据。

### PD 测试与指标对应

看板选择 `mocker-disagg`，在第 4 期目录分别运行下面两条命令。第一组结束、请求排空后留约 10 秒空闲，再运行第二组：

```bash
python3 demo/pd-load.py prefill
python3 demo/pd-load.py decode
```

两组默认各发请求 60 秒、并发 32。脚本只发负载，监控由 Prometheus 持续采集，不需要脚本查询监控或导出报告。

在“**03 · PD 分离：Prefill 与 Decode 分别忙在哪里？**”分区，先看“实际输入/输出长度”，再对照两侧的执行与等待请求：**长输入、短输出主要增加 P 的工作量；短输入、长输出主要增加 D 的工作量。** 需要进一步解释时，再看 KV 占用、延迟和吞吐：

| 要回答的问题 | 面板 | 指标 / 口径 |
| --- | --- | --- |
| 两侧是否都接到了请求？ | P / D 各 Pod 处理请求速率 | `dynamo_component_requests_total`，筛选 `dynamo_endpoint="generate"`，按 `role,pod` 区分 |
| 哪一侧正在执行、哪一侧排队？ | Prefill 执行与等待请求；Decode 执行与等待请求 | `vllm:num_requests_running`、`vllm:num_requests_waiting`，每 2 秒采样；短峰值可能漏采 |
| 哪一侧的 KV 池占用较高？ | P / D 各 Pod KV 占用 | `vllm:kv_cache_usage_perc`，0～1 的占用比例；不是命中率或 GPU 利用率 |
| 这轮确实是长输入或长输出吗？ | 请求实际输入 / 输出长度 | `dynamo_frontend_input_sequence_tokens`、`dynamo_frontend_output_sequence_tokens` 的窗口 `_sum / _count` |
| 吞吐是否变化？ | Frontend 输入 / 输出 token 吞吐 | `dynamo_frontend_input_tokens_total`、`dynamo_frontend_output_tokens_total` 的每秒增量 |
| 是否有请求失败？ | Frontend 请求结果 | `dynamo_frontend_requests_total` 按 `status` 分组；客户端错误直接显示在终端 |
| 一侧处理请求花了多久？ | P / D 请求处理耗时 | `dynamo_component_request_duration_seconds` 的窗口均值；是组件请求生命周期，不能当纯计算时间 |
| 用户等待是否变长？ | 服务表现：TTFT、ITL、请求总耗时 | `dynamo_frontend_time_to_first_token_seconds`、`dynamo_frontend_inter_token_latency_seconds`、`dynamo_frontend_request_duration_seconds` |
| 扩容是否落地？ | Kubernetes 期望与就绪副本 | kube-state-metrics，按 `component` 看 Prefill 是否仍为 1、Decode 是否变成 2 |

一个用户请求通常分别经过 P、D，因此两侧 `generate` 计数不能相加作为用户请求数。Decode 的请求生命周期可能包含等待 Prefill、KV 交接和生成；两侧处理耗时也不能相加得到 TTFT。带宽对照仍看下面的传输说明，Mocker 不会凭空产生真实 NIXL 指标。

每次只运行选定的负载，终端显示起止时间和 Grafana 回放链接。`--seconds` 表示提交请求的时长，最后一批会等待完成。模拟 KV 交接时，用第 5 期 `kv-transfer-test.py` 的 `transfer` 串行发长输入请求，对照两档模拟带宽下的延迟；真实环境的补充说明另外使用 `smoke` 发 3 条短请求检查连通性。两种场景都结合 Grafana 确认 P、D 两侧处理情况。

指标缺失或无样本时保持空白，不能解释为零延迟。模拟引擎未饱和时，等待请求为 0 也属于正常结果。实际输出可能提前结束，先确认输入/输出长度，再解释哪一侧更忙。

### KV 交接观测

模拟演示见第 5 期（KV Cache 交接），重点对照 Mocker 的两档模拟带宽。真实 vLLM / NIXL 配置、输入长度对照和故障排查放在对应的补充讲解中。

Mocker 带宽实验比较请求总耗时、TTFT，不能把它们标为纯 KV 传输耗时。演示时先等三个 Pod 都 `READY=1/1`，再确认采集为 `3 / 3`；采集成功只代表监控端口可访问。先运行 `smoke` 检查链路，再运行 `transfer`，核对 P、D 两侧处理计数，比较两档带宽下的延迟曲线。

补充说明真实环境时，再介绍 `vllm-disagg` 的 NIXL 面板：`transfer` 每次使用新前缀，减少 Decode 直接复用缓存导致没有传输的情况；实际验证还需核对 NIXL 传输计数与字节量增加，再对照 TTFT。

### Planner 自动扩缩容

选择 `mocker-planner`，观察“Decode KV token → Planner 目标副本 → Kubernetes 期望与就绪副本 → 输出吞吐”。KV 面板展示每个引擎的活跃与排队 KV token 之和；除以该引擎的容量才是 Planner 使用的压力比例。本例容量为 65,536 token，4% / 1% 阈值约对应 2,621 / 655 token。

目标副本指标保存最近一次决策，并不表示每次采样都重新触发扩容。本教程每侧至少保留 1 个 Worker，看板过滤了指标初始化时的 0。目标变为 2 后，还要等 Kubernetes 就绪副本跟上；模型配置和 tokenizer 下载慢时，这段间隔可能超过 90 秒，因此本节负载预留 5 分钟。

负载结束后继续观察约 1 分钟，把回放结束时间延长到覆盖缩容。短窗口输出速率会保留一段尾部，Worker 退出后该 Worker 的 KV 曲线会消失；这些都要结合就绪副本读，不能把曲线消失单独当成缩容证据。

## 指标口径与查询

完整 PromQL 位于 [dashboard.json](./dashboard.json)，不是脚本生成的模拟曲线。下面用 `mocker-kv` 与 20 秒窗口举例。

**实际处理者**：只统计 Worker 的 `generate` 端点，排除内部 KV 查询。

```promql
sum by (pod) (
  rate(dynamo_component_requests_total{
    job="dynamo-worker",dgd="mocker-kv",dynamo_endpoint="generate"
  }[20s])
)
```

**路由预计命中率**：先求各计数器的速率，再汇总并相除；结果是窗口内每次路由的预计命中率平均值，不是 Worker 实测命中比例。

```promql
sum(rate(dynamo_component_router_kv_hit_rate_sum{job="dynamo-frontend",dgd="mocker-kv"}[20s]))
/
sum(rate(dynamo_component_router_kv_hit_rate_count{job="dynamo-frontend",dgd="mocker-kv"}[20s]))
```

**平均 TTFT**：直方图 `_sum / _count` 的窗口增量；P95 则由桶估算。

```promql
1000 * sum(rate(dynamo_frontend_time_to_first_token_seconds_sum{dgd="mocker-kv"}[20s]))
/
sum(rate(dynamo_frontend_time_to_first_token_seconds_count{dgd="mocker-kv"}[20s]))
```

分母为 0 时保留无数据，不填成 0 延迟或 0 命中率。低流量时分位数仅供参考。真实 vLLM 的缓存计数器和 NIXL 指标取决于镜像中的引擎版本；本机无 GPU，真机面板需在对应环境验证。NIXL 字节/s 是按墙钟时间计算的数据速率，不等同于链路峰值带宽。

### 真实 KV 传输的查询

下面补充说明真实环境中的指标，供自行部署 vLLM 后参考。届时在 Grafana Explore 选择已配置的 Prometheus 数据源，时间范围对齐脚本的 `transfer` 阶段。查询使用 20 秒窗口，分别查看同一 Decode Pod 的曲线，并比较两组稳定区间；不把 Pod 更新或预热阶段混入对照。

**窗口内记录的传输次数**：检查是否发生实际交接。`increase` 会对采样边界做外推，可能出现小数；精确对账还需同一 Pod 的累计值与日志。

```promql
sum by (pod) (
  increase(vllm:nixl_bytes_transferred_count{
    job="dynamo-worker",dgd="vllm-disagg",role="decode"
  }[20s])
)
```

**平均每次传输字节量**：用于比较真实 vLLM 补充示例中 40 / 120 次句子重复的两组输入。

```promql
sum by (pod) (rate(vllm:nixl_bytes_transferred_sum{job="dynamo-worker",dgd="vllm-disagg",role="decode"}[20s]))
/
sum by (pod) (rate(vllm:nixl_bytes_transferred_count{job="dynamo-worker",dgd="vllm-disagg",role="decode"}[20s]))
```

**平均每次传输耗时，单位毫秒**：与看板的 NIXL 平均耗时口径相同。

```promql
1000 * sum by (pod) (rate(vllm:nixl_xfer_time_seconds_sum{job="dynamo-worker",dgd="vllm-disagg",role="decode"}[20s]))
/
sum by (pod) (rate(vllm:nixl_xfer_time_seconds_count{job="dynamo-worker",dgd="vllm-disagg",role="decode"}[20s]))
```

上述计数与耗时属于连接器观测，不能与 P、D 的请求生命周期耗时直接相加。无传输的窗口不计算均值，指标未导出时先检查 Worker 的 `/metrics` 和日志。[vLLM 0.33.0 NIXL 指标定义](https://docs.vllm.ai/en/v0.33.0/features/nixl_connector_usage/#metrics-reference)

## 排查无数据

- **监控刚启动，业务面板全部空白**：尚未部署 Dynamo 时属于预期。部署后刷新实例列表，确认所选实例、时间范围与采集目标；新实例先等待发现和至少两次采样，未发请求的部分指标尚未建立。
- **有历史曲线，但看不到新实验**：先把固定回放时间切回“最近 15 分钟”，再核对终端 C 转发的 Service、Grafana 实例和脚本的 `--deployment` 是否一致。
- **Grafana 网页打不开**：检查终端 B 的端口转发；如果 Grafana Pod 已更新，重新建立转发。页面打不开与 Prometheus 是否仍在采集需要分别检查。
- **采集正常数不足**：转发 Prometheus 并打开 Targets，查看具体目标的错误。
- **只有某些行空白**：Planner、真机 vLLM / NIXL 面板只在相应服务中产生数据；轮询没有 KV 路由命中率。不要统一补零。
- **副本或调度面板空白**：确认 `dynamo-observe-state` 就绪；只装 Frontend 采集拿不到 Kubernetes 状态。
- **Prometheus Pending**：检查 PVC 和默认 StorageClass；该配置保留实验历史，不会自动退回临时盘。

```bash
kubectl -n dynamo-lab port-forward svc/dynamo-observe-prometheus 19090:9090
```

[Prometheus Targets](http://127.0.0.1:19090/targets) 应包含每个 Frontend 和每个 Worker 的独立 Pod IP。这里用于排障，正式演示保留 Grafana 画面。

修改配置或 dashboard.json 后再次执行 `kubectl apply -k demo/observability`。Kustomize 的 ConfigMap 内容哈希会触发监控 Deployment 更新，Prometheus 历史仍保存在 PVC 中。

## 官方依据

- [Dynamo 1.7.0 指标目录](https://github.com/ai-dynamo/dynamo/blob/v1.7.0/docs/fern/pages/reference/observability/metrics-catalog.mdx)：Frontend、Worker、路由器、Planner 与 Mocker 的指标及适用条件。
- [Prometheus Kubernetes 服务发现](https://prometheus.io/docs/prometheus/latest/configuration/configuration/#kubernetes_sd_config)：逐 Pod 目标与 relabel 配置。
- [Grafana 文件预置](https://grafana.com/docs/grafana/latest/administration/provisioning/)：数据源和看板自动载入。
- [kube-state-metrics Deployment 指标](https://github.com/kubernetes/kube-state-metrics/blob/v2.17.0/docs/metrics/workload/deployment-metrics.md)：期望与就绪副本的口径。
- [vLLM 指标](https://docs.vllm.ai/en/stable/usage/metrics/)、[vLLM 0.33.0 NixlConnector](https://docs.vllm.ai/en/v0.33.0/features/nixl_connector_usage/)：真机缓存与传输观测。
