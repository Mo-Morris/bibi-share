# Dynamo实战演示：第 3 期 · KV 感知路由：把请求送到有缓存的 Worker

[知识首页](../../../README.md) / [模型与推理服务](../../README.md) / [Dynamo 实战](../README.md) 

> **前置**：已完成[第 1 期 · 环境搭建](../01-environment-setup/README.md)和[第 2 期 · 聚合服务](../02-aggregated-serving/README.md)，`mocker-agg` 当前为 2 个 Worker。
>
> 本期命令在本期目录执行：`cd 02-模型与推理服务/dynamo/03-kv-routing`

推理时，相同的前缀（比如同一份系统提示词或文档）如果已经在某个 Worker 上算过，KV Cache 可以直接复用。KV 感知路由要做的，就是把请求送到最可能命中缓存的那个 Worker。

本期的负载脚本是 [kv-cache-test.py](./demo/kv-cache-test.py)：交替问两个问题，所有请求共享同一段手册前缀；加 `--fresh-prefix` 时每个请求换一个开头，用作反向对照。

## 1. 先看轮询

如果 `mocker-agg` 还不是双 Worker，先恢复：

📄 本步配置：[mocker-agg-two-workers.yaml](../02-aggregated-serving/demo/mocker-agg-two-workers.yaml)

```bash
kubectl apply -f ../02-aggregated-serving/demo/mocker-agg-two-workers.yaml
```

终端 C 转发 `mocker-agg`，在 Grafana 确认采集为 `3 / 3`，然后运行：

```bash
kubectl -n dynamo-lab port-forward svc/mocker-agg-frontend 8000:8000   # 终端 C
python3 demo/kv-cache-test.py --deployment mocker-agg                  # 终端 A
```

脚本交替问两个问题，共 24 次。在“每个 Worker 的累计处理请求”里，两个 Worker 的曲线都在上升：轮询把请求平均分散了。

## 2. 再看 KV 路由

[mocker-kv.yaml](./demo/mocker-kv.yaml) 给 Frontend 加上 `--router-mode kv`：

📄 本步配置：[mocker-kv.yaml](./demo/mocker-kv.yaml)

```bash
kubectl apply -f demo/mocker-kv.yaml
kubectl -n dynamo-lab port-forward svc/mocker-kv-frontend 8000:8000   # 终端 C，先停掉旧转发
python3 demo/kv-cache-test.py --deployment mocker-kv
```

这次同前缀的请求主要落在同一个 Worker 上，它的曲线持续上升，另一条基本持平；“路由预计 KV 命中率”随重复请求升高。路由也会考虑负载，Worker 很忙时不保证每次都命中同一个。

**反向对照：** 让每个请求都换一个开头，命中率应该明显回落：

```bash
python3 demo/kv-cache-test.py --fresh-prefix --deployment mocker-kv
```

> 这里的命中率是路由器的预估值，Mocker 的 KV 状态也是模拟的。[指标说明](https://github.com/ai-dynamo/dynamo/blob/v1.7.0/docs/fern/pages/reference/observability/metrics-catalog.mdx)

## 3. 服务发现

把 Worker 缩回 1 个，看 Frontend 能否自动感知：

📄 本步配置：[mocker-kv-one-worker.yaml](./demo/mocker-kv-one-worker.yaml)

```bash
kubectl apply -f demo/mocker-kv-one-worker.yaml
curl -fsS http://127.0.0.1:8000/v1/chat/completions -H 'Content-Type: application/json' -d @../02-aggregated-serving/demo/chat.json
```

“Frontend 发现的可用 Worker”从 2 变为 1，请求仍然正常返回，不需要改任何 Frontend 配置。

## 补充：真实 vLLM 的 KV 路由

[vllm-kv.yaml](./demo/vllm-kv.yaml) 包含两个 vLLM Worker（共 2 张 GPU）。Worker 开启前缀缓存，并通过 `--kv-events-config` 把真实缓存事件发布给路由器；`PYTHONHASHSEED` 统一设为 `0`，保证各 Worker 计算的块哈希一致。

📄 本步配置：[vllm-kv.yaml](./demo/vllm-kv.yaml)

```bash
kubectl apply -f demo/vllm-kv.yaml
kubectl -n dynamo-lab port-forward svc/vllm-kv-frontend 8000:8000
python3 demo/kv-cache-test.py --deployment vllm-kv
kubectl delete -f demo/vllm-kv.yaml
```

真实环境下可以在 Grafana“真机专用”里，用“vLLM 引擎报告的前缀命中比例”和路由预估值互相核对。参考：[官方 KV 路由示例](https://github.com/ai-dynamo/dynamo/blob/v1.7.0/examples/backends/vllm/deploy/agg_router.yaml)

## 本期配套文件

| 文件 | 用途 |
| --- | --- |
| [demo/kv-cache-test.py](./demo/kv-cache-test.py) | 同前缀 / 新前缀请求，`--rounds`、`--interval`、`--fresh-prefix` 可调 |
| [demo/mocker-kv.yaml](./demo/mocker-kv.yaml) | KV 路由实例：Frontend `--router-mode kv` + 2 Worker |
| [demo/mocker-kv-one-worker.yaml](./demo/mocker-kv-one-worker.yaml) | 同一实例缩回 1 个 Worker，验证服务发现 |
| [demo/vllm-kv.yaml](./demo/vllm-kv.yaml) | 真实 vLLM KV 路由，需要 2 张 GPU |

看板读法与 PromQL 见第 1 期的[监控说明](../01-environment-setup/demo/observability/README.md#轮询重复前缀与新前缀)。

上一期：[第 2 期 · 聚合服务](../02-aggregated-serving/README.md)
