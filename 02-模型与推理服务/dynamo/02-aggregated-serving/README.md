# Dynamo实战演示：第 2 期 · 聚合服务：跑通 Frontend → Worker 链路并手动扩容

[知识首页](../../../README.md) / [模型与推理服务](../../README.md) / [Dynamo 实战](../README.md)

> **前置**：已完成[第 1 期 · 环境搭建](../01-environment-setup/README.md)，监控和 Dynamo Platform 都已就绪，终端 B 保持 Grafana 转发。
>
> 本期命令在本期目录执行：`cd 02-模型与推理服务/dynamo/02-aggregated-serving`

## 1. 部署聚合服务

先从最简单的形态开始：一个 Worker 同时负责 Prefill 和 Decode，称为**聚合模式**。

[mocker-agg.yaml](./demo/mocker-agg.yaml) 用 `python3 -m dynamo.mocker` 启动模拟 Worker（镜像是 `dynamo-planner:1.7.0`，里面打包了 Mocker 依赖）。

📄 本步配置：[mocker-agg.yaml](./demo/mocker-agg.yaml)

```bash
kubectl apply -f demo/mocker-agg.yaml
kubectl -n dynamo-lab get dgd,pods,services
```

Mocker 不加载模型权重，但启动时仍会从 Hugging Face 下载 `Qwen/Qwen3-0.6B` 的配置和 tokenizer。如果 Worker 一直是 `Running 0/1`，先看日志是否停在 `Pre-fetching model from HuggingFace`：下载完成前，启动探针的 `9090/live` 端口可能还没开始监听，需要检查 Pod 能否访问 Hugging Face。

等 Frontend 和 Worker 都就绪，在 Grafana 选择 `mocker-agg`，采集应为 `2 / 2`。然后在终端 C 转发：

```bash
kubectl -n dynamo-lab port-forward svc/mocker-agg-frontend 8000:8000
```

终端 A 发一个请求，`model` 要和 Worker 的 `--model-name` 一致：

```bash
curl -fsS http://127.0.0.1:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{
    "model": "Qwen/Qwen3-0.6B",
    "messages": [{"role": "user", "content": "你好，请用一句话介绍自己。"}],
    "max_tokens": 32,
    "stream": false
  }' \
  -w '\nHTTP %{http_code}\n'
```

返回 `choices` 和 `HTTP 200`，说明 Frontend → Worker 的链路通了。Mocker 返回的是模拟 token，内容没有实际语义，这很正常。

也可以直接使用本期准备好的请求体：[chat.json](./demo/chat.json)（非流式）和 [chat-stream.json](./demo/chat-stream.json)（流式）。

```bash
curl -fsS http://127.0.0.1:8000/v1/chat/completions -H 'Content-Type: application/json' -d @demo/chat.json
curl -fsSN http://127.0.0.1:8000/v1/chat/completions -H 'Content-Type: application/json' -d @demo/chat-stream.json
```

**补充：换成真实 vLLM 要改什么**

[vllm-agg.yaml](./demo/vllm-agg.yaml) 是对应的真实版本，需要 1 张 GPU：镜像换成 `vllm-runtime:1.7.0`，命令换成 `python3 -m dynamo.vllm`，并申请 `nvidia.com/gpu: "1"`。

📄 本步配置：[vllm-agg.yaml](./demo/vllm-agg.yaml)

```bash
kubectl apply -f demo/vllm-agg.yaml
kubectl -n dynamo-lab port-forward svc/vllm-agg-frontend 8000:8000
curl -fsSN http://127.0.0.1:8000/v1/chat/completions -H 'Content-Type: application/json' -d @demo/chat-stream.json
kubectl delete -f demo/vllm-agg.yaml   # 验证完释放 GPU
```

两份配置的参数差异：

| 参数 | Mocker | 真实 vLLM |
| --- | --- | --- |
| 模型 | `--model-path` 读配置和 tokenizer，`--model-name` 指定 API 模型名 | `--model` 加载权重，需要时再加 `--served-model-name` |
| 模拟专用 | `--engine-type vllm`、`--speedup-ratio 1.0` | 不需要 |
| KV 容量 | `--num-gpu-blocks-override 1024`，每块 64 token，共 65,536 个槽位 | 省略，由 vLLM 按显存计算 |
| 调度上限 | `--max-num-seqs 16`、`--max-num-batched-tokens 1024` | 相同 |
| 角色 | `--disaggregation-mode agg / prefill / decode` | 相同 |

参考：[官方 Mocker 示例](https://github.com/ai-dynamo/dynamo/blob/v1.7.0/examples/backends/mocker/deploy/agg.yaml)、[官方 vLLM 示例](https://github.com/ai-dynamo/dynamo/blob/v1.7.0/examples/backends/vllm/deploy/agg.yaml)、[Mocker 参数](https://docs.nvidia.com/dynamo/v1.7.0/reference/components/mocker-cli-reference)、[Dynamo vLLM 参数](https://docs.nvidia.com/dynamo/v1.7.0/reference/backends/v-llm-configuration)

## 2. 手动扩容聚合 Worker

[mocker-agg-two-workers.yaml](./demo/mocker-agg-two-workers.yaml) 沿用同一个实例名，只把 Worker 副本数改成 2：

📄 本步配置：[mocker-agg-two-workers.yaml](./demo/mocker-agg-two-workers.yaml)

```bash
kubectl apply -f demo/mocker-agg-two-workers.yaml
kubectl -n dynamo-lab get pods -l nvidia.com/dynamo-graph-deployment-name=mocker-agg
```

在 Grafana 的“Kubernetes 期望与就绪副本”里，Worker 期望值先变成 2，就绪值随后跟上，Frontend 保持 1。

**这个双 Worker 的 `mocker-agg` 保留给第 3 期**，作为 KV 路由的轮询对照。

## 本期配套文件

| 文件 | 用途 |
| --- | --- |
| [demo/mocker-agg.yaml](./demo/mocker-agg.yaml) | Mocker 聚合服务：1 Frontend + 1 Worker |
| [demo/mocker-agg-two-workers.yaml](./demo/mocker-agg-two-workers.yaml) | 同一实例扩到 2 个 Worker |
| [demo/vllm-agg.yaml](./demo/vllm-agg.yaml) | 真实 vLLM 聚合服务，需要 1 张 GPU |
| [demo/chat.json](./demo/chat.json)、[demo/chat-stream.json](./demo/chat-stream.json) | 非流式 / 流式请求体 |

上一期：[第 1 期 · 环境搭建](../01-environment-setup/README.md)
