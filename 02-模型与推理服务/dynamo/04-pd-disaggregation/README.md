# Dynamo实战演示：第 4 期 · PD 分离：让 Prefill 和 Decode 各干各的

[知识首页](../../../README.md) / [模型与推理服务](../../README.md) / [Dynamo 实战](../README.md)

> **前置**：已完成[第 1 期 · 环境搭建](../01-environment-setup/README.md)，终端 B 保持 Grafana 转发。
>
> 本期命令在本期目录执行：`cd 02-模型与推理服务/dynamo/04-pd-disaggregation`

一次推理分两个阶段：**Prefill** 一次性处理全部输入，计算密集；**Decode** 逐个生成输出 token，受显存带宽限制。两者混在一个 Worker 里会互相干扰，PD 分离就是把它们交给不同的 Worker。

## 1. 原生 vLLM 部署 PD 分离的工作原理

vLLM 本身就具备 PD 分离的引擎能力。以 **vLLM 0.33.0 + NixlConnector + 官方示例代理** 为例，同一台双卡机器上由 Proxy、Prefill Worker、Decode Worker 三个进程协作完成一次推理：

![vLLM 原生 PD 分离数据走向与交互原理：控制面 Proxy 仅转发请求与取货单，数据面由 Decode 通过 NIXL 直接从 Prefill 显存拉取 KV Cache，读完通知 Prefill 解锁归还缓存池](./images/vllm-pd-dataflow.png)

一次请求的数据走向拆成**控制面**和**数据面**两条路——**Proxy 只传文本与“取货单”，不碰 KV 数据；KV Cache 由 Decode 直接从 Prefill 显存拉取**：

- **控制面（HTTP + 取货单，①–④、⑥）**：
  - Proxy（`:8000`）收到用户请求后，先将请求改写为 `max_tokens=1`、`do_remote_decode=True` 发给 Prefill（`:8100`）；
  - Prefill 在 GPU 0 算完输入对应的 KV Cache，给这批 KV Block 加上**防覆盖租约锁**（默认 30s，Decode 排队时会自动发心跳续租），并向 Proxy 返回 `kv_transfer_params`（包含 `block_ids` 和 Prefill 的侧信道地址 `:5600`，相当于一张“取货单”）；
  - Proxy 再把**原始请求**连同这张 `kv_transfer_params` 转发给 Decode（`:8200`），待 Decode 拉完 KV 并开始生成后，将 token 流式回传给客户端。
- **数据面（P ↔ D 点对点直连，⑤a–⑤c）**：
  - **⑤a 首次 ZMQ 握手**：Decode 第一次连上某个 Prefill 时，通过侧信道端口（`:5600`）交换 NIXL 显存注册元数据（仅首连做一次，后续请求复用）；
  - **⑤b NIXL 异步 `READ`**：Decode 根据取货单主动发起单边拉取，底层经 UCX（同机 CUDA IPC / NVLink，跨机 RDMA）直接把 KV 从 GPU 0 显存搬到 GPU 1 显存；等待期间是异步的，不阻塞 GPU 1 上其他正在进行的 Decode 请求；
  - **⑤c Notification 解锁**：读完后 NIXL 自动发通知给 Prefill **解锁并归还缓存池**。这里“解锁”并不等于清空数据——显存充裕时这批 KV 仍留在 Prefix Cache 里供后续复用，显存紧张时才会按 LRU 淘汰。

## 2. 原生 vLLM 部署 PD 分离的启动命令

按上面的架构，在同一台双卡机器上需要手动启动三个进程：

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

原生方式的局限集中在最上面的代理层：P、D 的地址是写死在代理启动参数里的，想从 1P1D 扩成 1P2D，就得重启代理或自己实现服务发现与路由。（以上命令未在本地实测，参考自 [vLLM NIXL 文档](https://docs.vllm.ai/en/v0.33.0/features/nixl_connector_usage/#basic-usage-on-the-same-host)。）

## 3. Dynamo 集成之后 PD 分离的工作原理

换成 Dynamo 之后，**底层数据面不变，接管的是整个控制面与编排层**：

![Dynamo 集成之后 PD 分离的工作原理：控制面由 Dynamo Frontend 自动发现 P/D 并完成两段路由，数据面依然沿用 vLLM 与 NIXL 显存直拉](./images/dynamo-pd-dataflow.png)

对比原生 vLLM，核心变化有三点：

- **自动注册与发现**：Prefill 和 Decode Worker 启动后分别以 `prefill` / `decode` 角色自动向服务发现（本系列集群使用 Kubernetes API）注册；增减副本时 Frontend 自动感知，不再需要手工维护 IP/端口列表。
- **Frontend 内置两段路由**：当 Frontend 发现同一模型同时存在 P 和 D 时，会自动在内部激活 `Prefill Router → Decode Router` 两段路由，替代外部的 `toy_proxy_server.py`——先路由给 Prefill Pod 拿到封装了 `kv_transfer_params` 的 `disaggregated_params`，再路由给 Decode Pod 继续生成。
- **底层数据面原样沿用**：真实 GPU 环境下，计算仍由 vLLM 完成，KV 仍由 `NixlConnector` 在 P 与 D 之间点对点拉取（ZMQ 首次握手 → NIXL 异步 `READ` → Notification 解锁归还缓存池）。

三个角色各自运行在独立 Pod 中的核心启动命令如下（完整 Kubernetes 配置见 [vllm-disagg.yaml](./demo/vllm-disagg.yaml)）：

```bash
python3 -m dynamo.frontend --router-mode round-robin                    # Frontend
python3 -m dynamo.vllm --model Qwen/Qwen3-0.6B --disaggregation-mode prefill \
  --kv-transfer-config '{"kv_connector":"NixlConnector","kv_role":"kv_producer","kv_load_failure_policy":"fail"}'
python3 -m dynamo.vllm --model Qwen/Qwen3-0.6B --disaggregation-mode decode \
  --kv-transfer-config '{"kv_connector":"NixlConnector","kv_role":"kv_consumer","kv_load_failure_policy":"fail"}'
```

`--disaggregation-mode` 是 Dynamo 的角色参数，`--kv-transfer-config` 原样沿用 vLLM 的连接器配置。

| 要处理的事情 | 原生 vLLM + 示例代理 | Dynamo |
| --- | --- | --- |
| 串起 P、D 两个阶段 | 单独运行代理 | Frontend 内部完成 |
| 找到可用的 P、D | 启动代理时写死地址 | Worker 自动注册和发现 |
| 从 1P1D 扩到 1P2D | 启动新 D，再更新代理 | 改 DGD 里 D 的 `replicas` |
| 模型计算与 KV 传输 | vLLM + NIXL | 同样是 vLLM + NIXL |

一句话总结：**vLLM 提供了 PD 分离的引擎能力，Dynamo 把分开的引擎组织成一个能统一接收请求、自动发现实例、独立扩容的服务。** 参考：[Dynamo 自动 PD 路由](https://docs.nvidia.com/dynamo/v1.7.0/knowledge-base/modular-components/router/disaggregated-serving)

## 4. Dynamo PD 分离编排实战

### 4.1 用 Mocker 部署 PD 分离

先释放前几期的聚合实例，再通过 `DynamoGraphDeployment`（DGD）部署 [mocker-disagg.yaml](./demo/mocker-disagg.yaml)：

📄 本步配置：[mocker-disagg.yaml](./demo/mocker-disagg.yaml)

```bash
kubectl -n dynamo-lab delete dgd mocker-agg mocker-kv --ignore-not-found --wait=true
kubectl apply -f demo/mocker-disagg.yaml
kubectl -n dynamo-lab get dgd,pods,services
```

> **为什么 `mocker-disagg.yaml` 里没有 `--kv-transfer-config`？**  
> 本步实战跑的是纯 CPU 的 `dynamo.mocker`（计时 + 记账模拟），没有真实 GPU 显存和 NIXL，因此**不需要也不支持** vLLM 的 `--kv-transfer-config` 参数；本期重点观察的是 Dynamo 控制面的两段路由与 P/D 独立负载分离（Mocker 模拟 KV 传输带宽的参数会在第 5 期专门演示）。真实 GPU 部署对应的 [vllm-disagg.yaml](./demo/vllm-disagg.yaml) 中已经完整配置了 `--kv-transfer-config`（`NixlConnector` + `kv_producer` / `kv_consumer`）。

Frontend、Prefill、Decode 各一个 Pod 就绪后，终端 C 切换转发：

```bash
kubectl -n dynamo-lab port-forward svc/mocker-disagg-frontend 8000:8000
```

### 4.2 分别给 P 和 D 加压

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
