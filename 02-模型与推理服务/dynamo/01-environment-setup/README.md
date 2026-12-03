# Dynamo实战演示：第 1 期 · 环境搭建：监控与 Dynamo Platform

[知识首页](../../../README.md) / [模型与推理服务](../../README.md) / [Dynamo 实战](../README.md)

NVIDIA Dynamo 是一个分布式推理服务框架：它不替代 vLLM 这类推理引擎，而是把多个引擎实例组织成一套服务，负责请求路由、Prefill / Decode 分离、实例发现和扩缩容。

本系列基于 **Dynamo 1.7.0**，用 Mocker 模拟 vLLM 来实践这些能力。Mocker 模拟模型计算、KV 状态和耗时，Dynamo 自身的 Frontend、路由、Planner 和 Operator 都真实运行，所以**一台没有 GPU 的普通 Kubernetes 集群就能跟着做**。每期结尾也会补充真实 vLLM 的对应写法，方便你之后上 GPU 环境验证。

![Mocker 用“计时 + 记账”模拟推理：只记录调度和缓存状态、按耗时模型等待，再合成 token；Frontend、Router 和网络通信照常运行](./images/mocker-explained.png)

![Dynamo 官方八项能力与本系列范围：实践 KV 感知路由、PD 分离、Planner、Grove，只介绍 KVBM、ModelExpress，暂不展开 AISimulate 和容错](./images/dynamo-capabilities-scope.png)

这一期把后面所有实验共用的环境一次准备好：监控和 Dynamo Platform（含 Grove 与 KAI）。

## 1. 准备环境

你需要：

- Kubernetes **1.30.0 及以上**，有一个默认 StorageClass（Prometheus 申请 2 GiB 持久卷）；
- `kubectl`、Helm、Python 3.9+；
- 节点能拉取镜像，Pod 能访问 Hugging Face 下载模型配置和 tokenizer。

本期命令都在本期目录下执行：

```bash
cd 02-模型与推理服务/dynamo/01-environment-setup
kubectl config current-context
kubectl get nodes
kubectl get storageclass
```

确认 context 指向练习集群、节点 `Ready`、有一个标记为 `(default)` 的 StorageClass。

建议开三个终端，后面每一期都沿用：

| 终端 | 用途 |
| --- | --- |
| A | 执行部署命令和负载脚本 |
| B | 保持 Grafana 端口转发（本机 `3300`） |
| C | 保持当前实验的 Frontend 端口转发（本机 `8000`），切换实验时更换目标 |

## 2. 先把监控跑起来

先部署 Prometheus、Grafana 和 kube-state-metrics，再部署 Dynamo。这样从第一个请求开始就有记录，后面所有实验都在同一条时间轴上对比。

在终端 A 执行：

📄 本步配置：[observability/kustomization.yaml](./demo/observability/kustomization.yaml)、[observability/stack.yaml](./demo/observability/stack.yaml)

```bash
kubectl create namespace dynamo-lab --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -k demo/observability
```

三个 Deployment 都是 `1/1`、`kubectl -n dynamo-lab get pvc` 显示 `Bound` 就可以了。PVC 一直 `Pending` 时，先检查默认 StorageClass。

在终端 B 打开 Grafana，并一直保持：

```bash
kubectl -n dynamo-lab port-forward svc/dynamo-observe-grafana 3300:3000
```

浏览器访问 [Dynamo 实验看板](http://127.0.0.1:3300/d/dynamo-lab)，数据源和看板已经预置好。现在还没有部署 Dynamo，面板显示 `No data` 是正常的。

之后每组实验都按同一个节奏来：

1. 终端 C 转发本组的 Frontend，Grafana 顶部选择同名实例，确认“采集正常 / 全部目标”数字对得上；
2. 先留 10 秒左右的空闲记录，再在终端 A 跑本期 `demo/` 下的脚本；
3. 脚本结束后会输出一个 Grafana 回放链接，可以直接对比前后两组。

> 脚本的 `--deployment` 参数只用来生成回放链接，**不会切换请求目标**。请求始终发往 `127.0.0.1:8000`，切换实验时记得先在终端 C 换转发。

看板的面板说明、PromQL 和无数据排查见[监控说明](./demo/observability/README.md)。

## 3. 安装 Dynamo Platform

一次性安装 Dynamo Operator，以及第 8 期要用的 Grove `v0.2.0-beta1` 和 KAI `v0.17.0`：

📄 本步配置：[platform-values.yaml](./demo/platform-values.yaml)

```bash
mkdir -p .lab
helm pull https://helm.ngc.nvidia.com/nvidia/ai-dynamo/charts/dynamo-platform-1.7.0.tgz --destination .lab
helm upgrade --install dynamo-platform .lab/dynamo-platform-1.7.0.tgz \
  --namespace dynamo-system --create-namespace \
  -f demo/platform-values.yaml --wait --timeout 15m
```

两个容易踩的坑：

- **Grove 和 KAI 必须在第一次** `helm install` **时就打开。** Helm 只在首次安装时应用子 chart 的 CRD，先装一个不带它们的版本、以后再 upgrade 打开，会因为 CRD 不存在而失败。
- 安装末尾可能报 `queue-validation.kai.scheduler` connection refused。这是 KAI 的队列校验服务还没启动好，等 Pod 都 Running 后把上面的 `helm upgrade --install` 再执行一次即可。

检查结果：

```bash
kubectl get crd dynamographdeployments.nvidia.com \
  podcliquesets.grove.io podcliquescalinggroups.grove.io podcliques.grove.io \
  queues.scheduling.run.ai podgroups.scheduling.run.ai
kubectl -n dynamo-system get pods
```

CRD 都存在，Operator、`grove-operator`、`kai-*`、`queue-controller`、`podgroup-controller`、`pod-grouper`、`admission`、`binder` 都是 Running。

## 本期配套文件

| 文件 | 用途 |
| --- | --- |
| [demo/observability/](./demo/observability/README.md) | Prometheus、Grafana、kube-state-metrics 与预置看板，后续各期共用 |
| [demo/platform-values.yaml](./demo/platform-values.yaml) | Dynamo Platform 1.7.0 的 Helm values，首次安装即开启 Grove 与 KAI |
