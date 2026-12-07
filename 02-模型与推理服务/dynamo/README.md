# Dynamo 实战：用 Mocker 不依赖 GPU 跑通路由、PD 分离与自动扩缩容等特性

[知识首页](../../README.md) / [模型与推理服务](../README.md)

NVIDIA Dynamo 是一个分布式推理服务框架：它不替代 vLLM 这类推理引擎，而是把多个引擎实例组织成一套服务，负责请求路由、Prefill / Decode 分离、实例发现和扩缩容。

本系列基于 **Dynamo 1.7.0**，用 Mocker 模拟 vLLM，**一台没有 GPU 的普通 Kubernetes 集群就能跟着做**；每期结尾补充真实 vLLM 的对应写法。共 8 期：第 1 期搭建环境，之后每期讲一个特性，每期的配置和演示脚本都放在该期目录的 `demo/` 下，命令也在该期目录执行。

| 期数 | 做什么 | 看什么 | 本期脚本 |
| --- | --- | --- | --- |
| [第 1 期 · 环境搭建](./01-environment-setup/README.md) | 部署监控、安装 Dynamo Platform（含 Grove、KAI） | 看板就绪、CRD 与控制器 Running | — |
| [第 2 期 · 聚合服务](./02-aggregated-serving/README.md) | 部署一个同时做 P、D 的 Worker，再扩到 2 个 | 链路跑通，副本变化 | `curl` + `chat.json` |
| [第 3 期 · KV 感知路由](./03-kv-routing/README.md) | 同一前缀反复提问，对比轮询与 KV 路由 | 请求落到哪个 Worker、预计命中率 | `kv-cache-test.py` |
| [第 4 期 · PD 分离](./04-pd-disaggregation/README.md) | 把 Prefill 和 Decode 拆开，分别加压 | P、D 各自的忙碌程度 | `pd-load.py` |
| [第 5 期 · KV Cache 交接](./05-kv-transfer/README.md) | 把模拟带宽从 1 GB/s 降到 0.1 GB/s | 常见 GPU 的互联带宽，以及模拟带宽对 TTFT 和请求耗时的影响 | `kv-transfer-test.py` |
| [第 6 期 · Decode 独立扩容](./06-decode-scaling/README.md) | 手动给 Decode 加一个副本 | 吞吐与排队 | `decode-load.py` |
| [第 7 期 · Planner 自动扩缩容](./07-planner-autoscaling/README.md) | 让 Planner 按负载自动增减 Decode | 目标副本、就绪副本、吞吐 | `planner-load.py` |
| [第 8 期 · Grove 与 KAI](./08-grove-kai/README.md) | 用 BusyBox 演示整组扩缩容与成组调度，再交给 DGD 自动生成 | 终端里的 Pod 变化 | `kubectl` |

各期共用第 1 期的监控（[监控说明](./01-environment-setup/demo/observability/README.md)）；后面的期数只引用前面已经发布的期目录中的文件。

## 目录结构

```text
dynamo/
├── README.md                    # 本系列目录
├── 01-environment-setup/        # 监控、Platform values
├── 02-aggregated-serving/       # mocker-agg*、vllm-agg、请求体
├── 03-kv-routing/               # mocker-kv*、vllm-kv、kv-cache-test.py
├── 04-pd-disaggregation/        # mocker-disagg、vllm-disagg、pd-load.py
├── 05-kv-transfer/              # mocker-transfer-*、kv-transfer-test.py
├── 06-decode-scaling/           # mocker-disagg-two-decode、decode-load.py
├── 07-planner-autoscaling/      # mocker-planner、planner-load.py
└── 08-grove-kai/                # grove/*、mocker-grove
```

每期目录内统一为 `README.md`（正文）+ `demo/`（配置与脚本），有配图时再加 `images/`。`.lab/` 用于存放下载的 Helm chart 等本地临时文件，已在 `.gitignore` 中忽略。
