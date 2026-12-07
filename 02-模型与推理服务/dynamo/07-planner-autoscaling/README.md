# Dynamo实战演示：第 7 期 · Planner 自动扩缩容：按负载自动增减 Decode

[知识首页](../../../README.md) / [模型与推理服务](../../README.md) / [Dynamo 实战](../README.md)

> **前置**：已完成[第 1 期 · 环境搭建](../01-environment-setup/README.md)，建议先看[第 6 期 · Decode 独立扩容](../06-decode-scaling/README.md)。
>
> 本期命令在本期目录执行：`cd 02-模型与推理服务/dynamo/07-planner-autoscaling`

第 6 期是我们手动改副本数。这一期交给 Planner：**空闲 1P1D → Decode 压力上升 → 自动变成 1P2D → 负载结束 → 自动回到 1P1D**。

## 1. 引入 Planner 后的整体架构

对比[第 4 期 · PD 分离](../04-pd-disaggregation/README.md#3-dynamo-集成之后-pd-分离的工作原理)的架构，这一期在原有请求与数据主链路（①–⑥）之外，补上了一条由 **Planner + Dynamo Operator** 组成的自动扩缩容闭环（A–D）：

![Dynamo 引入 Planner 后的整体架构图：上半部保留 Frontend 两段路由与 P/D 数据面交接，下半部新增 Planner 经 ZMQ 实时感知负载、PATCH DGD 驱动 Operator 增减 Decode 副本并由 Frontend 自动发现无感分流的完整闭环](./images/dynamo-planner-architecture.png)

- **请求与数据主链路（①–⑥，沿用第 4 期）**：Frontend（`:8000`）内置 `Prefill Router → Decode Router` 两段路由，先路由给 Prefill 拿到取货单（`disaggregated_params`），再路由给 Decode；P 与 D 之间完成 KV Cache 交接（真实环境为 vLLM + NIXL 显存直拉，本期 Mocker 模拟推理与 KV 占用）。
- **自动扩缩容闭环（A–D，本期新增）**：
  - **A. ZMQ 事件面实时上报**：Prefill / Decode Worker 通过 `DYN_EVENT_PLANE: zmq` 持续上报 `ForwardPassMetrics`（队列与 KV 占用），Planner 直接订阅实时负载；
  - **B. Planner 决策并 PATCH DGD**：在 `optimization_target: load` 模式下，Planner 每 5 秒检查一次阈值和 GPU 预算（本例 `max_gpu_budget = 3`），Decode KV 压力 ≥ 4% 时触发 `SCALE_UP`（`1P2D`），全部 Decode < 1% 时触发 `SCALE_DOWN`（`1P1D`），直接 PATCH DGD 修改目标副本数；
  - **C. Operator 更新 Deployment**：Dynamo Operator 监听到 DGD 变化后，自动拉起或回收 `Decode #2` Pod；
  - **D. 服务发现自动纳管**：新 Decode Pod 就绪后自动向 K8s API 注册，Frontend 实时感知并开始无感分流，原有的 P、D 和 Frontend 全程不重启。
- **旁路监控（Prometheus + Grafana）**：采集 Frontend（`:8000`）、Worker（`:9090`）、Planner（`:9085`）和 K8s 副本指标，仅用于看板观察，**不参与 `load` 模式的扩缩决策**。

## 2. Planner 配置

[mocker-planner.yaml](./demo/mocker-planner.yaml) 在 Frontend、Prefill、Decode 之外多了一个 Planner。关键配置：

| 配置 | 含义 |
| --- | --- |
| `optimization_target: load` | 按实时负载阈值决策，每 5 秒检查一次 |
| Decode 阈值 4% / 1% | 任一 D 的 KV 压力 ≥ 4% 时扩容，全部 D < 1% 时缩容，至少保留 1 个 |
| 模拟 GPU 预算 3 | 每个 P/D 占 1，保留 1 个 P 后最多 2 个 D；不申请真实 GPU |

KV 压力 =（活跃 KV token + 排队 KV token）÷ 单个 Worker 的 KV 容量。本例容量 65,536 token，4% / 1% 约对应 2,621 / 655 token。这组阈值是为演示调的，不能直接用于生产。[Planner 配置说明](https://github.com/ai-dynamo/dynamo/blob/v1.7.0/docs/fern/pages/reference/components/planner-configuration.mdx)

配置里有两个必须注意的地方：

- 必须显式写 `prefill_engine_num_gpu: 1` 和 `decode_engine_num_gpu: 1`。Mocker 没有 GPU 资源声明，缺少这两项 Planner 会启动失败；
- Planner 容器要同时声明 `system: 9090`（健康探针）和 `planner-metrics: 9085`（监控采集），只写 9085 会导致探针失败。

## 3. 部署并加压

小集群先删掉上一期的实例腾出资源，再部署：

📄 本步配置：[mocker-planner.yaml](./demo/mocker-planner.yaml)

```bash
kubectl -n dynamo-lab delete dgd mocker-disagg --ignore-not-found
kubectl apply -f demo/mocker-planner.yaml
kubectl -n dynamo-lab get pods -l nvidia.com/dynamo-graph-deployment-name=mocker-planner
```

四个 Pod 就绪后，终端 C 切换转发，Grafana 选择 `mocker-planner`（采集 `4 / 4`），然后用本期的 [planner-load.py](./demo/planner-load.py) 加压 5 分钟（默认 32 并发、300 秒）：

```bash
kubectl -n dynamo-lab port-forward svc/mocker-planner-frontend 8000:8000
python3 demo/planner-load.py
```

负载时间留得长一些，是因为新的 D 启动时仍要下载模型配置和 tokenizer。负载太短的话，新 Pod 还没就绪负载就结束了，Planner 会撤回扩容。

在 Grafana 按这个顺序看：**Decode KV token → Planner 目标副本 → Kubernetes 就绪副本 → 输出吞吐**。脚本结束后再多看 1 分钟，等待缩容。

## 4. 结果解读

**本地实测结果**：5 分钟内 4,401 个请求全部成功，全程没有手动改副本。

- 负载开始约 8 秒，D 的 KV token 超过阈值，Planner 记录 `SCALE_UP`，D 的目标副本变为 2；
- 约 20 秒后新 D 就绪，输出吞吐从约 2,000 升到约 3,900 token/s；
- 负载结束后，KV 压力归零，Planner 记录 `SCALE_DOWN`，D 回到 1；
- Prefill 全程为 1，预算为 3 时没有出现第三个 D。

没有扩容时，依次检查：KV token 是否达到阈值、GPU 预算、Planner 日志。如果目标已是 2 而就绪仍为 1，问题在新 Pod 的启动或调度上。

```bash
kubectl -n dynamo-lab logs -l nvidia.com/dynamo-graph-deployment-name=mocker-planner,nvidia.com/dynamo-component=Planner --tail=50
```

真实环境把 `backend` 改成 `vllm`，Worker 沿用第 4 期 [vllm-disagg.yaml](../04-pd-disaggregation/demo/vllm-disagg.yaml) 的配置，阈值和 GPU 预算按实际负载确定。[官方 vLLM Planner 示例](https://github.com/ai-dynamo/dynamo/blob/v1.7.0/examples/backends/vllm/deploy/disagg_planner.yaml)

看板读法见[监控说明](../01-environment-setup/demo/observability/README.md#planner-自动扩缩容)。

## 本期配套文件

| 文件 | 用途 |
| --- | --- |
| [demo/planner-load.py](./demo/planner-load.py) | 5 分钟 Decode 持续负载，`--seconds`、`--concurrency`、`--output-tokens` 可调 |
| [demo/mocker-planner.yaml](./demo/mocker-planner.yaml) | Frontend + Prefill + Decode + Planner，load 模式自动扩缩 Decode |

上一期：[第 6 期 · Decode 独立扩容](../06-decode-scaling/README.md)
