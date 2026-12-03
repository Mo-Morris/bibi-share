# Grove 编排演示配置

[返回第 8 期：Grove 与 KAI](../../README.md)

这些 YAML 用 BusyBox 做角色占位，演示 Grove 的启动依赖、整组扩缩容和 KAI 成组调度，不执行推理，单节点、无 GPU 集群即可运行。已于 2026-12-02 在本地 minikube 上按第 8 期正文逐步实测。

使用 Dynamo Platform 1.7.0 内置的 Grove v0.2.0-beta1（`grove.io/v1beta1`）与 KAI v0.17.0。命令在 `02-模型与推理服务/dynamo/08-grove-kai/` 目录执行，所有现象直接在终端用 `kubectl get pods` 观察。

| 文件 | 内容 | 实测结果 |
| --- | --- | --- |
| [basic.yaml](./basic.yaml) | 1 Leader + 2 Worker，Worker 等 Leader Ready | Worker 停在 `Init:0/1` 约 16 秒；整组 3 → 6 → 3 个 Pod |
| [service.yaml](./service.yaml) | Frontend + Prefill 实例组 + Decode 实例组 | 只扩 Decode，整套 7 → 10 → 7 个 Pod |
| [queue-300m.yaml](./queue-300m.yaml) | 本实验专用父队列与 300m 子队列 | 只够一个 250m 成员 |
| [gang-partial.yaml](./gang-partial.yaml) | 两个成员，`minAvailable: 1` | 一个 Running，一个 Pending |
| [gang-full.yaml](./gang-full.yaml) | 两个成员，`minAvailable: 2` | 两个都 Pending，PodGroup 报 `OverLimit` |
| [queue-600m.yaml](./queue-600m.yaml) | 同一子队列提高到 600m | 两个成员都分到节点 |

**不要直接对整个目录执行 `kubectl apply -f`**：两个成组调度对照共用同一个队列，必须先删除 `gang-partial`，再运行 `gang-full`。

`kubectl scale pcsg/...` 调整的是集群里的实际组数，不修改本地 YAML。需要从初始状态重做时，删除对应 PodCliqueSet 后重新应用。

第 8 期第 5 节使用 [mocker-grove.yaml](../mocker-grove.yaml)：提交带 `nvidia.com/enable-grove: "true"` 注解的 DynamoGraphDeployment，观察 Operator 自动生成的 `pcs`、`pclq` 以及 KAI PodGroup。

参考：[Grove 整组扩缩容](https://github.com/ai-dynamo/grove/blob/v0.2.0-beta1/docs/user-guide/01_core-concepts/03_pcsg_intro.md)、[启动依赖示例](https://github.com/ai-dynamo/grove/blob/v0.2.0-beta1/operator/samples/simple/simple2-explicit-startup-order.yaml)、[KAI 队列](https://github.com/kai-scheduler/KAI-Scheduler/blob/v0.17.0/docs/queues/README.md)、[Dynamo 多节点编排](https://docs.nvidia.com/dynamo/v1.7.0/kubernetes/installation/multinode-orchestration)。
