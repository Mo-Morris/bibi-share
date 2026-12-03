# Dynamo实战演示：第 4 期 · PD 分离：让 Prefill 和 Decode 各干各的

[知识首页](../../../README.md) / [模型与推理服务](../../README.md) / [Dynamo 实战](../README.md)

> **前置**：已完成[第 1 期 · 环境搭建](../01-environment-setup/README.md)，终端 B 保持 Grafana 转发。
>
> 本期命令在本期目录执行：`cd 02-模型与推理服务/dynamo/04-pd-disaggregation`

一次推理分两个阶段：**Prefill** 一次性处理全部输入，计算密集；**Decode** 逐个生成输出 token，受显存带宽限制。两者混在一个 Worker 里会互相干扰，PD 分离就是把它们交给不同的 Worker。

## 1. 原生 vLLM 能做，Dynamo 简化了什么

vLLM 本身就支持 PD 分离。以 vLLM 0.33.0 + NIXL 为例，同一台双卡机器上需要启动三样东西：

```bash
# 终端 1：Prefill，GPU 0，作为 KV 的生产者
CUDA_VISIBLE_DEVICES=0 VLLM_NIXL_SIDE_CHANNEL_PORT=5600 \
vllm serve Qwen/Qwen3-0.6B --port 8100 --max-model-len 4096 --enforce-eager \
  --kv-transfer-config '{"kv_connector":"NixlConnector","kv_role":"kv_producer","kv_load_failure_policy":"fail"}'
```

```bash
# 终端 2：Decode，GPU 1，作为 KV 的消费者
CUDA_VISIBLE_DEVICES=1 VLLM_NIXL_SIDE_CHANNEL_PORT=5601 \
vllm serve Qwen/Qwen3-0.6B --port 8200 --max-model-len 4096 --enforce-eager \
  --kv-transfer-config '{"kv_connector":"NixlConnector","kv_role":"kv_consumer","kv_load_failure_policy":"fail"}'
```

```bash
# 终端 3：官方示例代理，负责串联 P 和 D
mkdir -p .lab
curl -fL https://raw.githubusercontent.com/vllm-project/vllm/v0.33.0/tests/v1/kv_connector/nixl_integration/toy_proxy_server.py \
  -o .lab/vllm-pd-proxy-v0.33.0.py
python3 .lab/vllm-pd-proxy-v0.33.0.py --port 8000 \
  --prefiller-hosts 127.0.0.1 --prefiller-ports 8100 \
  --decoder-hosts 127.0.0.1 --decoder-ports 8200
```

代理做的事情是：先让 P 处理输入并生成 1 个 token，拿到 `kv_transfer_params`，再把它和原请求一起交给 D；D 通过 NIXL 从 P 拉取 KV，继续生成。**代理只传交接信息，KV 数据由两个 Worker 直接传输。**

问题在于，P、D 的地址是写死在代理启动参数里的。想多加一个 D，就得重启代理或自己做服务发现。（以上命令未在本地实测，参考自 [vLLM NIXL 文档](https://docs.vllm.ai/en/v0.33.0/features/nixl_connector_usage/#basic-usage-on-the-same-host)。）

**换成 Dynamo**，三个角色各自运行在独立 Pod 中（完整配置见 [vllm-disagg.yaml](./demo/vllm-disagg.yaml)）：

```bash
python3 -m dynamo.frontend --router-mode round-robin                    # Frontend
python3 -m dynamo.vllm --model Qwen/Qwen3-0.6B --disaggregation-mode prefill \
  --kv-transfer-config '{"kv_connector":"NixlConnector","kv_role":"kv_producer","kv_load_failure_policy":"fail"}'
python3 -m dynamo.vllm --model Qwen/Qwen3-0.6B --disaggregation-mode decode \
  --kv-transfer-config '{"kv_connector":"NixlConnector","kv_role":"kv_consumer","kv_load_failure_policy":"fail"}'
```

`--disaggregation-mode` 是 Dynamo 的角色参数，`--kv-transfer-config` 原样沿用 vLLM 的连接器配置。计算仍由 vLLM 完成，KV 仍由 NIXL 搬运；变化在于 Frontend 会自动发现同一模型的 P 和 D，在内部完成两段路由，不再需要外部代理。

| 要处理的事情 | 原生 vLLM + 示例代理 | Dynamo |
| --- | --- | --- |
| 串起 P、D 两个阶段 | 单独运行代理 | Frontend 内部完成 |
| 找到可用的 P、D | 启动代理时写死地址 | Worker 自动注册和发现 |
| 从 1P1D 扩到 1P2D | 启动新 D，再更新代理 | 改 DGD 里 D 的 `replicas` |
| 模型计算与 KV 传输 | vLLM + NIXL | 同样是 vLLM + NIXL |

一句话总结：**vLLM 提供了 PD 分离的引擎能力，Dynamo 把分开的引擎组织成一个能统一接收请求、自动发现实例、独立扩容的服务。** 参考：[Dynamo 自动 PD 路由](https://docs.nvidia.com/dynamo/v1.7.0/knowledge-base/modular-components/router/disaggregated-serving)

## 2. 用 Mocker 部署 PD 分离

先释放前几期的聚合实例，再部署 [mocker-disagg.yaml](./demo/mocker-disagg.yaml)：

📄 本步配置：[mocker-disagg.yaml](./demo/mocker-disagg.yaml)

```bash
kubectl -n dynamo-lab delete dgd mocker-agg mocker-kv --ignore-not-found --wait=true
kubectl apply -f demo/mocker-disagg.yaml
kubectl -n dynamo-lab get dgd,pods,services
```

Frontend、Prefill、Decode 各一个 Pod 就绪后，终端 C 切换转发：

```bash
kubectl -n dynamo-lab port-forward svc/mocker-disagg-frontend 8000:8000
```

## 3. 分别给 P 和 D 加压

本期的负载脚本是 [pd-load.py](./demo/pd-load.py)，可以发两种请求。Grafana 选择 `mocker-disagg`，展开“03 · PD 分离”分区。

**长输入、短输出**——让模型读很多、只回答一点：

```bash
python3 demo/pd-load.py prefill
```

“Prefill 执行与等待请求”明显上升，TTFT 也可能变长：输入越多，开始回答越慢。

等请求排空、空闲 10 秒后，再跑**短输入、长输出**：

```bash
python3 demo/pd-load.py decode
```

这次 Decode 一侧持续忙碌，可以结合输出吞吐和 ITL（相邻 token 间隔）一起看。

两条命令默认都是 32 并发、持续 60 秒。如果差异不明显，可以加 `--seconds 120` 或 `--concurrency 64`。**每个请求都会经过 P 和 D，只是工作量偏向不同的一侧。** 指标含义见[监控说明](../01-environment-setup/demo/observability/README.md#pd-测试与指标对应)。

`mocker-disagg` 保留给第 5、6 期继续使用。

**补充：真实 vLLM 版本**

[vllm-disagg.yaml](./demo/vllm-disagg.yaml) 是 1P1D 的真实 vLLM + NIXL 配置，至少需要 2 张 GPU。部署、交接验证与排障放在第 5 期（KV Cache 交接）的补充部分。

## 本期配套文件

| 文件 | 用途 |
| --- | --- |
| [demo/pd-load.py](./demo/pd-load.py) | `prefill` / `decode` 两种持续负载，`--seconds`、`--concurrency` 等可调 |
| [demo/mocker-disagg.yaml](./demo/mocker-disagg.yaml) | Mocker PD 分离：Frontend + 1 Prefill + 1 Decode |
| [demo/vllm-disagg.yaml](./demo/vllm-disagg.yaml) | 真实 vLLM + NIXL 的 1P1D 配置 |
| [demo/tests/](./demo/tests/test_pd_load.py) | 负载脚本的离线测试：`python3 -B -m unittest discover -s demo/tests` |

上一期：[第 3 期 · KV 感知路由](../03-kv-routing/README.md)
