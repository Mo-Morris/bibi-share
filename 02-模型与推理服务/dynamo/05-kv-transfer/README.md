# Dynamo实战演示：第 5 期 · KV Cache 交接：拆开之后多出来的开销

[知识首页](../../../README.md) / [模型与推理服务](../../README.md) / [Dynamo 实战](../README.md)

> **前置**：已完成[第 1 期 · 环境搭建](../01-environment-setup/README.md)和[第 4 期 · PD 分离](../04-pd-disaggregation/README.md)，终端 B 保持 Grafana 转发。
>
> 本期命令在本期目录执行：`cd 02-模型与推理服务/dynamo/05-kv-transfer`

PD 分离不是免费的：Prefill 算出的 KV Cache 要交给 Decode，这一步需要传输。带宽越低，用户等首个 token 的时间就越长。

Mocker 可以模拟这件事：它根据模型配置估算 KV 字节数，再按设定的带宽计算等待时间。本期的两份配置只有 `--kv-transfer-bandwidth` 不同，负载脚本是 [kv-transfer-test.py](./demo/kv-transfer-test.py)。

## 1. 1 GB/s 基线

📄 本步配置：[mocker-transfer-1-gbyte-s.yaml](./demo/mocker-transfer-1-gbyte-s.yaml)

```bash
kubectl apply -f demo/mocker-transfer-1-gbyte-s.yaml
kubectl -n dynamo-lab get pods -l nvidia.com/dynamo-graph-deployment-name=mocker-transfer -w
```

三个 Pod 都 `READY=1/1` 后（首次启动可能要几分钟，`Running` 不等于就绪），终端 C 转发并跑两段请求：

```bash
kubectl -n dynamo-lab port-forward svc/mocker-transfer-frontend 8000:8000
python3 demo/kv-transfer-test.py smoke
python3 demo/kv-transfer-test.py transfer --rounds 20
```

`smoke` 发 3 条短请求做预热，`transfer` 串行发 20 条长输入请求，每条换一个开头避免缓存复用。Grafana 选择 `mocker-transfer`，确认采集为 `3 / 3`。

## 2. 降到 0.1 GB/s

切到 0.1 GB/s，等新 Pod 就绪、旧 Pod 退出，重复同样的两条命令：

📄 本步配置：[mocker-transfer-100-mbyte-s.yaml](./demo/mocker-transfer-100-mbyte-s.yaml)

```bash
kubectl apply -f demo/mocker-transfer-100-mbyte-s.yaml
kubectl -n dynamo-lab get pods -l nvidia.com/dynamo-graph-deployment-name=mocker-transfer -w
python3 demo/kv-transfer-test.py smoke
python3 demo/kv-transfer-test.py transfer --rounds 20
```

Pod 重建后，终端 C 的转发可能断开，重新执行上面的 `port-forward` 即可。

## 3. 结果解读

**本地实测结果**（每组 20 条请求，平均输入约 1363 token，输出 8 token）：

| 均值 | 1 GB/s | 0.1 GB/s |
| --- | --- | --- |
| TTFT | 198 ms | 904 ms |
| 请求总耗时 | 247 ms | 952 ms |
| ITL | 6.89 ms | 6.76 ms |

TTFT 和总耗时都增加了约 706 ms，ITL 几乎不变——交接发生在首个 token 之前，不影响后续生成速度。

这个数字也能算出来：Qwen3-0.6B 每个 token 的 KV 约 57,344 字节，1363 token 约 78 MB，两档带宽下的传输时间约 78 ms 和 782 ms，差值约 704 ms，和实测吻合。总耗时没有变成 10 倍，是因为里面还包含计算和路由。[Mocker 传输时间模型](https://docs.nvidia.com/dynamo/v1.7.0/knowledge-base/concepts/simulation/simulation-model)

做完后释放实例（第 4 期的 `mocker-disagg` 保留给第 6 期）：

```bash
kubectl delete -f demo/mocker-transfer-100-mbyte-s.yaml
```

## 补充：真实 vLLM + NIXL 怎么配置和验证

以下步骤尚未在本地 GPU 环境实测，供自行验证参考。真实配置沿用第 4 期的 [vllm-disagg.yaml](../04-pd-disaggregation/demo/vllm-disagg.yaml)。

**环境要求**：至少 2 张空闲 GPU；镜像 `vllm-runtime:1.7.0`（对应 vLLM 0.33.0、NIXL 1.5.0、CUDA 13.0，驱动见[兼容表](https://docs.nvidia.com/dynamo/v1.7.0/reference/compatibility)）；Worker 之间网络互通。配套 YAML 给每个 Worker 挂载了最多 16 GiB 的内存型 `/dev/shm`。

**关键配置**：Prefill 用 `--disaggregation-mode prefill` + `kv_role: kv_producer`，Decode 用 `decode` + `kv_consumer`，两侧都要配 `NixlConnector`。Dynamo 1.7.0 已不再接受旧的 `--connector nixl`。`kv_load_failure_policy: fail` 让交接失败直接报错，便于排查；改成 `recompute` 时请求成功并不能证明交接成功。Mocker 的 `--kv-transfer-bandwidth`、`--kv-transfer-timing-mode`、`--bootstrap-ports` 不要复制到真实配置里。

**部署与验证：**

📄 本步配置：[vllm-disagg.yaml](../04-pd-disaggregation/demo/vllm-disagg.yaml)

```bash
kubectl apply -f ../04-pd-disaggregation/demo/vllm-disagg.yaml
kubectl -n dynamo-lab get pods -l nvidia.com/dynamo-graph-deployment-name=vllm-disagg -o wide -w
kubectl -n dynamo-lab port-forward svc/vllm-disagg-frontend 8000:8000
python3 demo/kv-transfer-test.py smoke --deployment vllm-disagg
python3 demo/kv-transfer-test.py transfer --rounds 20 --interval 2 --long-repeats 40 --short-output 8 --deployment vllm-disagg
python3 demo/kv-transfer-test.py transfer --rounds 20 --interval 2 --long-repeats 120 --short-output 8 --deployment vllm-disagg
```

**确认真的发生了传输**：请求成功只说明链路通了。还要看 Decode 的 NIXL 指标在每轮之后有没有增加：

```bash
DECODE_POD=$(kubectl -n dynamo-lab get pod -l nvidia.com/dynamo-graph-deployment-name=vllm-disagg,nvidia.com/dynamo-component-type=decode -o jsonpath='{.items[0].metadata.name}')
kubectl -n dynamo-lab exec "$DECODE_POD" -c main -- python3 -c '
from urllib.request import urlopen
names = ("vllm:nixl_bytes_transferred_sum", "vllm:nixl_bytes_transferred_count",
         "vllm:nixl_xfer_time_seconds_sum", "vllm:nixl_xfer_time_seconds_count",
         "vllm:nixl_num_failed_transfers")
text = urlopen("http://127.0.0.1:9090/metrics", timeout=10).read().decode()
print("\n".join(l for l in text.splitlines() if l.startswith(names)))
'
```

用前后两次的差值计算：平均每次传输字节 = 字节增量 ÷ 次数增量，平均耗时 = 耗时增量 ÷ 次数增量。Pod 重启会重置计数器。Grafana“真机专用”分区也有对应面板，PromQL 见[监控说明](../01-environment-setup/demo/observability/README.md#真实-kv-传输的查询)。

**常见问题：**

| 现象 | 优先检查 |
| --- | --- |
| Pod 一直 `Pending` | GPU 不足，或之前的真机实例没释放 |
| Worker 启动失败 | 驱动与运行时版本、显存、两侧连接器参数、`/dev/shm` |
| 长请求卡住或报 KV 错误 | 两侧日志中的 NIXL 握手和超时；Worker 间网络 |
| 以为走了 NVLink / RDMA 但耗时很高 | 配套 YAML 设置了 `UCX_PROTO_INFO=y`，在 Decode 日志里看实际协议（如 `cuda_ipc`、`tcp`、`rc_mlx5`）；用 `UCX_NET_DEVICES`、`UCX_TLS` 调整 |

同节点不一定走 NVLink，跨节点 RDMA 还需要 Pod 内能看到 RDMA 设备。参考：[NIXL 传输配置](https://docs.vllm.ai/en/v0.33.0/features/nixl_connector_usage/#transport-configuration)、[Dynamo KV 传输条件](https://docs.nvidia.com/dynamo/v1.7.0/kubernetes/disaggregated-serving/overview#enable-kv-transfer)

验证完释放 GPU：`kubectl delete -f ../04-pd-disaggregation/demo/vllm-disagg.yaml`

## 本期配套文件

| 文件 | 用途 |
| --- | --- |
| [demo/kv-transfer-test.py](./demo/kv-transfer-test.py) | `smoke` 预热 / `transfer` 串行长输入，`--rounds`、`--long-repeats` 等可调 |
| [demo/mocker-transfer-1-gbyte-s.yaml](./demo/mocker-transfer-1-gbyte-s.yaml) | 模拟 KV 交接带宽 1 GB/s |
| [demo/mocker-transfer-100-mbyte-s.yaml](./demo/mocker-transfer-100-mbyte-s.yaml) | 模拟 KV 交接带宽 0.1 GB/s |
| [demo/tests/](./demo/tests/test_kv_transfer.py) | 负载脚本的离线测试：`python3 -B -m unittest discover -s demo/tests` |

上一期：[第 4 期 · PD 分离](../04-pd-disaggregation/README.md)
