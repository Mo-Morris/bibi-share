# Dynamo实战演示：第 8 期 · Grove 与 KAI：当一个实例不止一个 Pod

[知识首页](../../../README.md) / [模型与推理服务](../../README.md) / [Dynamo 实战](../README.md)

> **前置**：已完成[第 1 期 · 环境搭建](../01-environment-setup/README.md)（安装 Platform 时已开启 Grove 与 KAI）。
>
> 本期命令在本期目录执行：`cd 02-模型与推理服务/dynamo/08-grove-kai`

前几期的例子里，一个 Decode 实例就是一个 Pod。但大模型往往要跨节点运行，一个实例可能变成 **1 个 Leader + 2 个 Worker**，扩容一次就要加完整的三个 Pod。

这和之前 [LWS 那期](../../../03-云原生与运维/lws/README.md)讲的是同一类问题。这一期继续用 `busybox:1.37` 做角色占位（不跑推理），在单节点、无 GPU 的集群上就能看到效果，所有现象都直接在终端里观察。配套文件见 [demo/grove/](./demo/grove/README.md)。

## 1. Grove 的三层结构

| 层次 | 资源（简称） | 本例 | 扩容意味着 |
| --- | --- | --- | --- |
| 同一角色的一组 Pod | `PodClique`（`pclq`） | 某个实例里的 2 个 Worker | 调整这个角色的 Pod 数 |
| 必须一起扩缩的实例 | `PodCliqueScalingGroup`（`pcsg`） | 1 Leader + 2 Worker | 多一整套 Leader + Workers |
| 完整服务 | `PodCliqueSet`（`pcs`） | Frontend + Prefill 组 + Decode 组 | 复制整套服务 |

本期主要操作 `pcsg`：**每增加一个副本，就增加一个完整实例需要的所有 Pod**。[Grove 整组扩缩容](https://github.com/ai-dynamo/grove/blob/v0.2.0-beta1/docs/user-guide/01_core-concepts/03_pcsg_intro.md)

Grove 和 KAI 在第 1 期已经装好，先确认一下：

```bash
kubectl get crd podcliquesets.grove.io podcliquescalinggroups.grove.io queues.scheduling.run.ai
```

## 2. 一组 Leader + Worker，像 LWS 一样

[basic.yaml](./demo/grove/basic.yaml) 描述一组 1 Leader + 2 Worker。Worker 配置了 `startsAfter: [leader]`，会等 Leader 就绪后再启动业务容器。

📄 本步配置：[basic.yaml](./demo/grove/basic.yaml)

```bash
kubectl apply -f demo/grove/basic.yaml
kubectl -n dynamo-lab get pods -l demo.dynamo/instance=grove-basic \
  -L demo.dynamo/role,grove.io/podcliquescalinggroup-replica-index -w
```

三个 Pod 同时创建，名字形如 `grove-basic-0-engine-0-leader-xxxxx`、`grove-basic-0-engine-0-worker-xxxxx`，但 Worker 先停在 `Init:0/1`：Grove 给它注入了一个 `grove-initc` 初始化容器，Leader 准备约 15 秒变为 Ready 后，Worker 才进入 `Running`。这和 LWS 的 `LeaderReady` 策略不同，LWS 是等 Leader 就绪后才创建 Worker Pod。按 `Ctrl+C` 结束观察。

想确认 Worker 当时在等谁，看初始化容器的日志，会看到它在等 `grove-basic-0-engine-0-leader`，Leader 就绪后随即放行：

```bash
kubectl -n dynamo-lab logs -l demo.dynamo/instance=grove-basic,demo.dynamo/role=worker \
  -c grove-initc --prefix --timestamps --tail=30
```

**扩到 2 组，再缩回 1 组：**

```bash
kubectl -n dynamo-lab scale pcsg/grove-basic-0-engine --replicas=2
kubectl -n dynamo-lab get pods -l demo.dynamo/instance=grove-basic \
  -L demo.dynamo/role,grove.io/podcliquescalinggroup-replica-index -w
```

新出现一套组编号为 `1` 的 Leader + 2 Worker，共 6 个 Pod，新组的 Worker 同样等待新组的 Leader。

```bash
kubectl -n dynamo-lab scale pcsg/grove-basic-0-engine --replicas=1
kubectl -n dynamo-lab get pods -l demo.dynamo/instance=grove-basic -w
```

组编号为 `1` 的三个 Pod 一起退出，回到 3 个。

## 3. 组合成一套 Prefill / Decode 服务

[service.yaml](./demo/grove/service.yaml) 把小组放进完整服务：1 个 Frontend，加上 Prefill 和 Decode 各一组 1 Leader + 2 Worker，共 7 个 Pod。

📄 本步配置：[service.yaml](./demo/grove/service.yaml)

```bash
kubectl apply -f demo/grove/service.yaml
kubectl -n dynamo-lab get pcsg
kubectl -n dynamo-lab get pods -l demo.dynamo/instance=grove-service \
  -L demo.dynamo/component,demo.dynamo/role,grove.io/podcliquescalinggroup-replica-index
```

**只给 Decode 加一个实例：**

```bash
kubectl -n dynamo-lab scale pcsg/grove-service-0-decode --replicas=2
kubectl -n dynamo-lab get pods -l demo.dynamo/instance=grove-service \
  -L demo.dynamo/component,demo.dynamo/role,grove.io/podcliquescalinggroup-replica-index -w
```

| 组件 | 扩容前 | 扩容后 |
| --- | --- | --- |
| Frontend | 1 | 1 |
| Prefill | 1 组 / 3 个 Pod | 1 组 / 3 个 Pod |
| Decode | 1 组 / 3 个 Pod | 2 组 / 6 个 Pod |
| 合计 | 7 | 10 |

新增的三个 Pod 都属于 Decode、组编号都是 `1`，原有 Pod 的名字和 AGE 不变。这就是第 6 期“Decode 独立扩容”在多 Pod 实例下的样子：**扩容单位从一个 Pod 变成了一整组**。

缩回原状：

```bash
kubectl -n dynamo-lab scale pcsg/grove-service-0-decode --replicas=1
```

## 4. 资源不够时：KAI 的成组调度

Grove 定义了“哪些 Pod 是一组”，但资源只够放下一部分成员时怎么办？

![独立副本可以各自服务，同一个跨节点推理引擎的协作成员可能需要到齐](./images/grove-why-gang.png)

独立副本少一个只是容量降低；而一个跨节点推理实例少了成员就根本无法工作，先占着资源反而浪费。**成组调度（gang scheduling）** 要求“要么全部分配，要么都不分配”，这由 KAI 调度器负责。

实验设计很简单：两个成员各请求 **250m CPU**，用 KAI 队列限制可用额度，只改最低成员数（`minAvailable`）。

| 阶段 | 队列额度 | 最低成员数 | 预期 |
| --- | --- | --- | --- |
| A | 300m | 1 | 一个分到节点，另一个等待 |
| B | 300m | 2 | 两个都等待 |
| C | 600m | 2 | 两个都分到节点 |

![同样资源下允许部分成员调度与要求整组等待的对照，以及增加额度后的变化](./images/grove-gang-scheduling-cases.png)

**A：允许部分成员先运行。**

📄 本步配置：[queue-300m.yaml](./demo/grove/queue-300m.yaml)、[gang-partial.yaml](./demo/grove/gang-partial.yaml)

```bash
kubectl apply -f demo/grove/queue-300m.yaml
kubectl apply -f demo/grove/gang-partial.yaml
kubectl -n dynamo-lab get pods -l demo.dynamo/instance=grove-gang-partial -o wide
```

一个 Pod 的 `NODE` 列有值，另一个为空、状态 `Pending`。看完删除 A，避免占用 B 的额度：

```bash
kubectl -n dynamo-lab delete pcs/grove-gang-partial --cascade=foreground --wait=true
```

**B：同样额度，要求两个都到齐。**

📄 本步配置：[gang-full.yaml](./demo/grove/gang-full.yaml)

```bash
kubectl apply -f demo/grove/gang-full.yaml
kubectl -n dynamo-lab get pods -l demo.dynamo/instance=grove-gang-full -o wide
kubectl -n dynamo-lab get podgroups.scheduling.run.ai
```

这次两个 Pod 都是 `Pending`、`NODE` 都为空：额度明明够放一个，但 KAI 宁可都不放。原因记录在 PodGroup 上，而不是 Pod 的事件里：

```bash
kubectl -n dynamo-lab get events --field-selector involvedObject.kind=PodGroup
```

```text
OverLimit: dynamo-grove-demo quota has reached the allowable limit of CPU cores.
Limit is 0.3 cores, currently 0 cores allocated and workload requested 0.5 cores.
```

KAI 是按整组的 0.5 核来判断的，不是按单个 Pod 的 0.25 核。

如果看不到 PodGroup，或者 Pod 的调度器不是 `kai-scheduler`，说明集成有问题，这种等待不能算验证成功。

**C：把额度提到 600m。**

📄 本步配置：[queue-600m.yaml](./demo/grove/queue-600m.yaml)

```bash
kubectl apply -f demo/grove/queue-600m.yaml
kubectl -n dynamo-lab get pods -l demo.dynamo/instance=grove-gang-full -o wide -w
```

两个 Pod 都分到了节点，`NODE` 列有值，随后变为 Running。

## 5. 放回 Dynamo：不用手写 PodCliqueSet

前面几步都是我们自己写 `PodCliqueSet`，目的是把 Grove 的结构拆开来看。实际用 Dynamo 时不需要这么做：你照常提交 `DynamoGraphDeployment`（DGD），由 Dynamo Operator 把它翻译成 Grove 资源。

先清理前面的 BusyBox 实验：

```bash
kubectl -n dynamo-lab delete pcs \
  grove-basic grove-service grove-gang-partial grove-gang-full \
  --ignore-not-found --cascade=foreground --wait=true
kubectl delete queues.scheduling.run.ai dynamo-grove-demo dynamo-grove-demo-root --ignore-not-found
```

小集群上如果第 7 期的 `mocker-planner` 还在，也先删掉腾出内存：`kubectl -n dynamo-lab delete dgd mocker-planner --ignore-not-found`。

[mocker-grove.yaml](./demo/mocker-grove.yaml) 就是第 2 期的 Mocker 聚合服务，只多了一行注解：

```yaml
metadata:
  name: mocker-grove
  annotations:
    nvidia.com/enable-grove: "true"
```

提交它，然后看集群里多出了什么：

📄 本步配置：[mocker-grove.yaml](./demo/mocker-grove.yaml)

```bash
kubectl apply -f demo/mocker-grove.yaml
kubectl -n dynamo-lab get dgd mocker-grove
kubectl -n dynamo-lab get pcs,pclq
kubectl -n dynamo-lab get pods -l nvidia.com/dynamo-graph-deployment-name=mocker-grove
```

我们没有写任何 Grove 资源，集群里却出现了：

```text
NAME                                 REPLICAS   AVAILABLE   ...
podcliqueset.grove.io/mocker-grove   1          1

NAME                                         MINAVAIL   REPLICAS   READY   SCHEDULED
podclique.grove.io/mocker-grove-0-frontend   1          1          1       1
podclique.grove.io/mocker-grove-0-worker     1          1          1       1
```

整个 DGD 变成一个 `pcs`，每个组件变成一个 `pclq`，Pod 名也随之变成 `mocker-grove-0-frontend-xxxxx`、`mocker-grove-0-worker-xxxxx`。

还有一件事是 Operator 自动做的：**这两个 Pod 已经交给 KAI 调度，并组成了一个 PodGroup。**

```bash
kubectl -n dynamo-lab get pods -l nvidia.com/dynamo-graph-deployment-name=mocker-grove \
  -o custom-columns='NAME:.metadata.name,SCHEDULER:.spec.schedulerName,QUEUE:.metadata.labels.kai\.scheduler/queue'
kubectl -n dynamo-lab get podgroups.scheduling.run.ai -o yaml | grep -A8 '^  spec:'
```

调度器是 `kai-scheduler`，队列是安装时创建的 `dynamo`，PodGroup 的 `minMember` 为 2（Frontend、worker 各至少 1 个）。也就是说，第 4 节手动搭的成组调度，在 DGD 里是默认开启的。资源不够时，两个 Pod 会一起停在 `Pending`，即使单独放下其中一个是够的，原因可以用 `kubectl -n dynamo-lab describe pod` 在事件里看到。

**扩容仍然改 DGD。** 把 worker 从 1 个改成 2 个：

```bash
kubectl -n dynamo-lab patch dgd mocker-grove --type=json \
  -p '[{"op":"replace","path":"/spec/components/1/replicas","value":2}]'
kubectl -n dynamo-lab get pclq -w
```

`mocker-grove-0-worker` 的 `REPLICAS` 变成 2，随后出现第二个 worker Pod：Operator 把 DGD 的变化同步给了 Grove。第 7 期的 Planner 调整副本数时走的也是这条路。注意 `MINAVAIL` 仍是 1，新增的 worker 不属于“必须到齐”的成员，资源不够时它单独等待，不影响已经在运行的服务。

这里的 worker 是单 Pod 实例，所以只对应 `pclq`。当组件配置为跨节点运行（例如一个实例由 Leader + Worker 组成），Operator 还会为它生成 `pcsg`，扩容单位就变成第 2 节中看到的整组。这需要多节点 GPU 环境，本期不展开，配置方法见 [Dynamo 多节点编排](https://docs.nvidia.com/dynamo/v1.7.0/kubernetes/installation/multinode-orchestration)。

![Planner 决定规模，Grove 管理角色及分组，KAI 检查资源并分配节点，Pod 随后启动和就绪](./images/grove-planner-kai-roles.png)

把整条链路串起来：**你提交 DGD，Planner 决定要几个实例，Operator 把它们翻译成 Grove 资源，Grove 组织角色并按组扩缩，KAI 在资源有限时整组分配节点。**

清理：

```bash
kubectl delete -f demo/mocker-grove.yaml
```

## 系列小结

| 能力 | 解决什么问题 | 本系列的观察 |
| --- | --- | --- |
| KV 感知路由 | 重复前缀不再重复计算 | 同前缀请求集中到同一 Worker |
| PD 分离 | Prefill、Decode 互不干扰 | 两种负载分别压在 P、D 上 |
| KV 交接 | 拆开后的额外开销 | 带宽降为 1/10，TTFT 增加约 706 ms |
| 独立扩容 | 哪里是瓶颈扩哪里 | 加一个 D，吞吐接近翻倍 |
| Planner | 按负载自动扩缩 | 1P1D → 1P2D → 1P1D |
| Grove + KAI | 多 Pod 实例的编排与调度 | 整组扩缩容，资源不足时整组等待 |

Mocker 让我们在没有 GPU 的情况下看清了这些机制的工作方式。数字来自模拟计算，不代表真实硬件性能；在 GPU 环境中，按各期的“补充”部分替换为真实 vLLM 配置即可继续验证。

## 本期配套文件

| 文件 | 用途 |
| --- | --- |
| [demo/grove/](./demo/grove/README.md) | BusyBox 占位的 Grove 结构与 KAI 成组调度对照 |
| [demo/mocker-grove.yaml](./demo/mocker-grove.yaml) | 开启 `nvidia.com/enable-grove` 的 Mocker 聚合服务 |
| [images/grove-handdrawn-prompts.json](./images/grove-handdrawn-prompts.json) | 本期三张手绘配图的生成提示词 |

上一期：[第 7 期 · Planner 自动扩缩容](../07-planner-autoscaling/README.md)
