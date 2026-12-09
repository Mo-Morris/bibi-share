# Grove 编排演示配置

[返回第 8 期：Grove 与 KAI](../../README.md)

这些 YAML 用 BusyBox 模拟**跨节点分布式大模型推理实例（`1 Leader + 2 Worker`）**，演示 Grove 的先后启动依赖、整组扩缩容和 KAI 成组调度，不执行真实推理，单节点、无 GPU 集群即可运行。

使用 Dynamo Platform 1.7.0 内置的 Grove v0.2.0-beta1（`grove.io/v1beta1`）与 KAI v0.17.0。命令在 `02-模型与推理服务/dynamo/08-grove-kai/` 目录执行，所有现象直接在终端用 `kubectl get pods` 观察。

| 文件 | 内容 | 预期现象 |
| --- | --- | --- |
| [basic.yaml](./basic.yaml) | 单个跨节点推理引擎组：`1 Leader + 2 Worker`，Worker 等 Leader Ready | Worker 停在 `Init:0/1` 约 15 秒；整组 3 → 6 → 3 个 Pod |
| [service.yaml](./service.yaml) | 三层先后依赖服务：`Leader → 2 Worker → Gateway` | 按 Leader → Worker → Gateway 依次就绪；只扩引擎组，整套 4 → 7 → 4 个 Pod |
| [queue-400m.yaml](./queue-400m.yaml) | 本实验专用父队列与 400m 子队列 | 够放 1 Leader + 1 Worker（300m），不够放整组（500m） |
| [gang-partial.yaml](./gang-partial.yaml) | `1 Leader (100m) + 2 Worker (各 200m)`，`worker.minAvailable: 1` | 1L + 1W 启动占走 300m，第 2 个 Worker Pending（半残实例） |
| [gang-full.yaml](./gang-full.yaml) | 同配置，仅改 `worker.minAvailable: 2`（整组最小 500m） | 3 个 Pod 全部 Pending，PodGroup 报 `OverLimit` |
| [queue-600m.yaml](./queue-600m.yaml) | 同一子队列提高到 600m | KAI 一次性分配 3 个节点，随后 Grove 按 `Leader → Worker` 依次启动 |

**不要直接对整个目录执行 `kubectl apply -f`**：两个成组调度对照共用同一个队列，必须先删除 `gang-partial`，再运行 `gang-full`。

`kubectl scale pcsg/...` 调整的是集群里的实际组数，不修改本地 YAML。需要从初始状态重做时，删除对应 PodCliqueSet 后重新应用。

第 8 期第 5 节使用 [mocker-grove.yaml](../mocker-grove.yaml)：提交带 `nvidia.com/enable-grove: "true"`、`nvidia.com/kai-scheduler-queue: dynamo-grove-demo` 和 `worker.multinode.nodeCount: 3` 的 DynamoGraphDeployment，配合 `queue-400m.yaml` / `queue-600m.yaml` 直接验证 Operator 自动生成的 `pcs`、`pcsg`、`pclq`、KAI 整组调度与整组扩容。

参考：[Grove 整组扩缩容](https://github.com/ai-dynamo/grove/blob/v0.2.0-beta1/docs/user-guide/01_core-concepts/03_pcsg_intro.md)、[启动依赖示例](https://github.com/ai-dynamo/grove/blob/v0.2.0-beta1/operator/samples/simple/simple2-explicit-startup-order.yaml)、[KAI 队列](https://github.com/kai-scheduler/KAI-Scheduler/blob/v0.17.0/docs/queues/README.md)、[Dynamo 多节点编排](https://docs.nvidia.com/dynamo/v1.7.0/kubernetes/installation/multinode-orchestration)。
