# Dynamo实战演示：第 6 期 · Decode 独立扩容：哪边是瓶颈就扩哪边

[知识首页](../../../README.md) / [模型与推理服务](../../README.md) / [Dynamo 实战](../README.md)

> **前置**：已完成[第 1 期 · 环境搭建](../01-environment-setup/README.md)和[第 4 期 · PD 分离](../04-pd-disaggregation/README.md)，终端 B 保持 Grafana 转发。
>
> 本期命令在本期目录执行：`cd 02-模型与推理服务/dynamo/06-decode-scaling`

PD 分离的一大好处是：哪边是瓶颈就扩哪边。第 4 期的 Decode 压力下，D 一侧排队严重，这一期只给 D 加一个副本。负载脚本是 [decode-load.py](./demo/decode-load.py)：短输入、长输出（每条 256 token），默认 32 并发、持续 60 秒。

## 1. 1P1D 基线

如果 `mocker-disagg` 不在了，先用第 4 期的配置恢复 1P1D：

📄 本步配置：[mocker-disagg.yaml](../04-pd-disaggregation/demo/mocker-disagg.yaml)

```bash
kubectl apply -f ../04-pd-disaggregation/demo/mocker-disagg.yaml
```

终端 C 切回 `mocker-disagg`，Grafana 选择同名实例，先跑一轮基线：

```bash
kubectl -n dynamo-lab port-forward svc/mocker-disagg-frontend 8000:8000
python3 demo/decode-load.py
```

## 2. 扩到 1P2D

请求排空后，应用 [mocker-disagg-two-decode.yaml](./demo/mocker-disagg-two-decode.yaml)：

📄 本步配置：[mocker-disagg-two-decode.yaml](./demo/mocker-disagg-two-decode.yaml)

```bash
kubectl apply -f demo/mocker-disagg-two-decode.yaml
kubectl -n dynamo-lab get deployments -l nvidia.com/dynamo-graph-deployment-name=mocker-disagg
```

等 Decode 就绪数到 2（Prefill 仍为 1）、“Frontend 发现的可用 Worker”中 Decode 也变成 2，用同样的参数再跑一轮：

```bash
python3 demo/decode-load.py
```

## 3. 结果解读

**本地实测结果**（32 并发、60 秒，每条输出 256 token，取稳定区间）：

| | 1P1D | 1P2D |
| --- | --- | --- |
| 完成请求数 | 496 | 928 |
| 输出吞吐 | 约 1,993 token/s | 约 3,899 token/s |
| D 平均等待请求 | 约 15.2 | 约 0.3 |
| 平均 ITL | 8.03 ms | 7.97 ms |
| 平均请求耗时 | 4.03 s | 2.09 s |

吞吐接近翻倍，排队基本消失，而每个 token 的生成速度没变——多出来的 D 让更多请求能同时开始生成。扩容过程中原有的 P、D、Frontend 都没有重启，两个 D 各处理了 464 条请求。

扩容不一定总能带来这样的收益。如果改善不明显，先看瓶颈是否其实在 Prefill 或 CPU。

想回到 1P1D，重新执行 `kubectl apply -f ../04-pd-disaggregation/demo/mocker-disagg.yaml` 即可。真实 vLLM 下同样是把 [vllm-disagg.yaml](../04-pd-disaggregation/demo/vllm-disagg.yaml) 里 Decode 的 `replicas` 改为 2，合计需要 3 张 GPU。

## 本期配套文件

| 文件 | 用途 |
| --- | --- |
| [demo/decode-load.py](./demo/decode-load.py) | Decode 持续负载，`--seconds`、`--concurrency`、`--output-tokens` 可调 |
| [demo/mocker-disagg-two-decode.yaml](./demo/mocker-disagg-two-decode.yaml) | 同一实例扩到 1 Prefill + 2 Decode |

上一期：[第 5 期 · KV Cache 交接](../05-kv-transfer/README.md)
