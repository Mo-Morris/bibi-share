# Dynamo实战演示：第 8 期 · Grove 与 KAI：当一个实例不止一个 Pod

[知识首页](../../../README.md) / [模型与推理服务](../../README.md) / [Dynamo 实战](../README.md)

> **前置**：已完成[第 1 期 · 环境搭建](../01-environment-setup/README.md)（安装 Platform 时已开启 Grove 与 KAI）。
>
> 本期命令在本期目录执行：`cd 02-模型与推理服务/dynamo/08-grove-kai`

前几期的例子里，无论是聚合 Worker、Prefill 还是 Decode，**一个推理实例就是一个单 Pod**，所以用普通 Deployment 就能独立启停和扩缩容。但遇到单机显存装不下的超大模型（需要跨多台机器做张量并行 TP / 流水线并行 PP），**一个推理实例本身就要由多个节点协作拼出来**——例如 **1 个 Leader（Rank 0 主节点）+ 2 个 Worker（Rank 1 / 2 从节点）**。

这种多 Pod 实例会同时带来三个普通 Deployment 解决不了的问题：

1. **启动有先后依赖**：Leader 必须先启动并初始化分布式通信后端，Worker 才能加入加载权重分片；往服务层看，路由网关（Gateway）也需要等整组跨节点引擎就绪后再对外放流。
2. **扩缩必须整组进退**：多加一个跨节点实例，不是多加一个 Worker Pod，而是一次性多出一整套 **1 Leader + 2 Worker**。
3. **资源不足时必须成组调度**：如果集群只剩够放 1 Leader + 1 Worker 的资源、放不下第 2 个 Worker，先占着部分资源也拼不出完整模型，反而造成 GPU 死等和浪费。

这和之前 [LWS 那期](../../../03-云原生与运维/lws/README.md)讲的是同一类编排问题，而 Dynamo 默认用 **Grove** 解决前两个问题，用 **KAI Scheduler** 解决第三个问题。

下面先用三张原理图把 **Grove 分层与启动依赖、KAI 成组调度、放回 Dynamo 的完整闭环** 讲清楚，再用 `busybox:1.37`（角色占位）和 Mocker 在单节点无 GPU 集群上逐项实操验证。配套文件见 [demo/grove/](./demo/grove/README.md)。

---

## 1. 核心原理：为什么需要 Grove 与 KAI

### 1.1 Grove 的三层结构与先后启动依赖

![Grove 三层结构（pcs / pcsg / pclq）、Leader → Worker → Gateway 先后启动依赖，以及 Grove 与 LWS 启动机制对照](./images/grove-hierarchy-startup.png)

Grove 把一套分布式推理服务拆成三层资源，各自负责不同粒度的扩缩容：

| 层次 | 资源（简称） | 本期示例（跨节点推理服务） | 扩容意味着 |
| --- | --- | --- | --- |
| 同一角色的一组 Pod | `PodClique`（`pclq`） | 引擎组内的 `2 个 Worker`，或独立的 `1 个 Gateway` | 只调整这个角色的 Pod 数 |
| 必须一起扩缩的实例组 | `PodCliqueScalingGroup`（`pcsg`） | `engine` 组：`1 Leader + 2 Worker` | 多一整套跨节点引擎（+3 个 Pod） |
| 完整服务拓扑 | `PodCliqueSet`（`pcs`） | `engine` 引擎组 + `gateway` 路由网关 | 复制整套服务 |

- **为什么不用 Prefill / Decode 来讲启动先后依赖？** 第 4–7 期讲过的 PD 分离里，Prefill 和 Decode 是对等的业务阶段，谁先起都行，靠 Frontend 动态发现，彼此之间**没有先后启动依赖**。真正存在严格先后依赖（`startsAfter`）的，是**单个跨节点引擎内部的 `Leader → Worker`**，以及**依赖后端引擎就绪后再接入流量的 `Engine → Gateway`**。（真实超大规模集群做跨机 PD 分离时，只是把这套 `1 Leader + N Worker` 的 `pcsg` 分别套在跨机 Prefill 和跨机 Decode 内部，本质完全一致。）
- **Grove 与 LWS 的核心区别（右上对照栏）**：LWS 的 `LeaderReady` 策略是“等 Leader Ready 之后，才去创建 Worker Pod”；而 Grove 配置 `startsAfter` 时，**Leader、Worker、Gateway 的所有 Pod 对象会同时创建**，Grove 自动给有依赖的 Pod 注入一个 `grove-initc` 初始化容器，让它先停在 `Init:0/1` 等上游角色 Ready 后再放行主容器。**正是因为所有 Pod 同时创建出来，后面的 KAI 调度器才看得到整组需求，从而做一次性成组调度。** 参考：[Grove 整组扩缩容](https://github.com/ai-dynamo/grove/blob/v0.2.0-beta1/docs/user-guide/01_core-concepts/03_pcsg_intro.md)

### 1.2 资源不够时：KAI 成组调度如何与 Grove 配合

Grove 定义了“哪些 Pod 必须是一组、谁先谁后启动”，但如果集群额度只够放下一半成员怎么办？继续拿同一套 **`1 Leader (100m) + 2 Worker (各 200m, startsAfter: [leader])`**（整组最小需要 **500m CPU**，对应真实集群的跨节点 GPU 卡位）来看三种场景对照：

![同一套 1 Leader + 2 Worker 跨节点引擎在 400m 与 600m 队列下的三阶段对照：A 允许部分调度导致占着资源却不完整，B KAI 成组调度整组等待，C 提额后先整组分配节点再按 startsAfter 顺序启动](./images/grove-kai-gang-scheduling.png)

- **A. 允许部分调度（`minAvailable: 1L + 1W`，最小需求 300m ≤ 400m）**：额度够放 1 个 Leader + 1 个 Worker，于是它们先拿到节点并按先后顺序跑起来，占走 300m，第 2 个 Worker 拿不到节点一直 `Pending`。结果是**占着资源却拼不出完整的 3 节点模型**。
- **B. KAI 成组调度（`minAvailable: 1L + 2W`，整组需求 500m > 400m）**：同一个 400m 队列，KAI 把 `1 Leader + 2 Worker` 视为同一个 `PodGroup`（`minMember=3`），按整组 0.5 核判断超限（事件报 `OverLimit`），**3 个 Pod 全部 `Pending`**，宁可全员等待，绝不先占半组资源。
- **C. 队列提额到 600m（整组需求 500m ≤ 600m）**：这里最能看清 **KAI 与 Grove 的两段接力**：
  1. **KAI 先负责“全员拿节点”**：额度满足 500m，KAI 一次性把 3 个 Pod 全部分配到节点上；
  2. **Grove 再负责“按顺序启动”**：分到节点后，`startsAfter: [leader]` 生效，2 个 Worker 经 `grove-initc` 等待 Leader Ready 后才一起进入 `Running`。

### 1.3 放回 Dynamo：Planner、Operator、Grove 与 KAI 的完整闭环

实际使用 Dynamo 时，不需要手写冗长的 `PodCliqueSet` YAML。照常提交 `DynamoGraphDeployment`（DGD），加上 `nvidia.com/enable-grove: "true"`（还可以用 `nvidia.com/kai-scheduler-queue` 指定自定义 KAI 队列，不写时默认使用 `dynamo` 队列），整个自动化链路就会跑起来：

![放回 Dynamo 后的完整编排与调度闭环：Planner 按负载 PATCH DGD，Dynamo Operator 翻译为 Grove 资源并交由 KAI 指定队列成组调度，下方对照单节点组件（pclq）与跨节点多机组件（nodeCount: 3 自动生成 pcsg 与整组调度）的映射](./images/grove-dynamo-architecture.png)

- **控制与调度主链路**：`Planner`（第 7 期，按负载自动 PATCH 副本数，也可手动改 DGD）→ `Dynamo Operator` 监听 DGD 并校验 KAI 队列存在后自动翻译为 Grove 资源 → `Grove` 管理角色分组（`pcs / pcsg / pclq`）与 `PodGang` → `KAI Scheduler` 按指定队列额度检查整组资源，满足 `minMember` 后一次性分配节点。
- **Operator 的两种自动映射**：
  - **单节点组件**（未配置 `multinode`）：每个组件映射为一个 `pclq`，扩容只增减单个 Pod，同时默认交给 KAI `PodGroup` 保护基础副本整组准入；
  - **跨节点多机组件**（配置 `multinode.nodeCount`）：Operator 自动为该组件生成 **`pcsg`**（`1 worker-ldr + (nodeCount - 1) worker-wkr`，扩容一次增加一整组 Pod）、自动注入 `DYNAMO_RANK` / `DYNAMO_LEADER_ADDRESS` 拓扑环境变量（在 TRT-LLM 多机或跨 Pod GMS 场景下还会自动注入 `startsAfter`），并由 KAI 按整组配额统一调度。在第 5 节里，我们将直接给单机 Mocker 配上 `multinode.nodeCount: 3` 和自定义队列 `dynamo-grove-demo`，在无 GPU 环境下把 **`DGD → pcsg 整组扩缩 + KAI 整组调度`** 完整跑通！

---

## 2. 实战一：单个跨节点引擎组（Leader → Worker 先后依赖与整组扩缩）

先把 Grove 和 KAI 在第 1 期装好的 CRD 确认一遍：

```bash
kubectl get crd podcliquesets.grove.io podcliquescalinggroups.grove.io queues.scheduling.run.ai
```

[basic.yaml](./demo/grove/basic.yaml) 用 `busybox:1.37` 模拟一个跨节点推理引擎组：**1 个 Leader（Rank 0 主节点，准备 15 秒后 Ready）+ 2 个 Worker（Rank 1 / 2 从节点）**。Worker 配置了 `startsAfter: [leader]`，两者共同划进名为 `engine` 的 `PodCliqueScalingGroup`。

📄 本步配置：[basic.yaml](./demo/grove/basic.yaml)

```bash
kubectl apply -f demo/grove/basic.yaml
kubectl -n dynamo-lab get pods -l demo.dynamo/instance=grove-basic \
  -L demo.dynamo/role,grove.io/podcliquescalinggroup-replica-index -w
```

观察终端变化：
- 3 个 Pod 会**同时创建**，名字形如 `grove-basic-0-engine-0-leader-xxxxx`、`grove-basic-0-engine-0-worker-xxxxx`；
- Leader 先启动运行，2 个 Worker 停在 `Init:0/1`（Grove 注入了 `grove-initc` 初始化容器）；
- 约 15 秒后 Leader 变为 `Ready`，2 个 Worker 的 `grove-initc` 随即退出，业务容器进入 `Running`。按 `Ctrl+C` 结束观察。

查看 Worker 初始化容器的日志，可以看到它明确在等待同组的 `grove-basic-0-engine-0-leader`：

```bash
kubectl -n dynamo-lab logs -l demo.dynamo/instance=grove-basic,demo.dynamo/role=worker \
  -c grove-initc --prefix --timestamps --tail=30
```

**把跨节点引擎组扩到 2 组，再缩回 1 组：**

```bash
kubectl -n dynamo-lab scale pcsg/grove-basic-0-engine --replicas=2
kubectl -n dynamo-lab get pods -l demo.dynamo/instance=grove-basic \
  -L demo.dynamo/role,grove.io/podcliquescalinggroup-replica-index -w
```

集群里立刻多出一整套组编号为 `1` 的 `1 Leader + 2 Worker`（共 6 个 Pod）。新组的 2 个 Worker 只等待新组的 Leader，不影响已经在运行的组 `0`。

缩回 1 组：

```bash
kubectl -n dynamo-lab scale pcsg/grove-basic-0-engine --replicas=1
kubectl -n dynamo-lab get pods -l demo.dynamo/instance=grove-basic -w
```

组编号为 `1` 的三个 Pod 一起退出，回到 3 个。

---

## 3. 实战二：三层先后依赖服务（Leader → Worker → Gateway）与引擎组扩容

[service.yaml](./demo/grove/service.yaml) 把上面的跨节点引擎组放进一套完整的有依赖服务里，验证三段严格启动链和局部整组扩容：

1. **`leader`**（`1 Pod`）：Rank 0 主节点，先启动初始化通信后端（约 15 秒后 Ready）；
2. **`worker`**（`2 Pod`，`startsAfter: [leader]`）：等 Leader Ready 后启动加载权重分片（约 10 秒后 Ready）；
3. **`gateway`**（`1 Pod`，`startsAfter: [worker]`）：独立路由网关，等整组跨节点引擎全部 Worker Ready 后再对外开放。

其中 `leader` 和 `worker` 归属 `engine` 缩放组（`pcsg`），`gateway` 作为独立 `pclq` 不随引擎组复制。

📄 本步配置：[service.yaml](./demo/grove/service.yaml)

```bash
kubectl apply -f demo/grove/service.yaml
kubectl -n dynamo-lab get pods -l demo.dynamo/instance=grove-service \
  -L demo.dynamo/component,demo.dynamo/role,grove.io/podcliquescalinggroup-replica-index -w
```

观察 4 个 Pod 的依次放行节奏：
- 刚创建时：`leader` 启动，`worker`（2 个）和 `gateway`（1 个）都停在 `Init:0/1`；
- 约 15 秒后：`leader` 变为 Ready → 2 个 `worker` 进入 `Running`（此时 `gateway` 仍在 `Init:0/1` 等 `worker`）；
- 再过约 10 秒：2 个 `worker` 变为 Ready → `gateway` 的 `grove-initc` 放行，最终 4 个 Pod 全部 `Running / Ready`。按 `Ctrl+C` 结束观察。

顺手查看 `gateway` 的 `grove-initc` 日志，确认它等待的对象正是 `grove-service-0-engine-0-worker`：

```bash
kubectl -n dynamo-lab logs -l demo.dynamo/instance=grove-service,demo.dynamo/role=gateway \
  -c grove-initc --timestamps --tail=30
kubectl -n dynamo-lab get pcsg
```

**只给跨节点推理引擎组加 1 个实例（Gateway 保持不动）：**

```bash
kubectl -n dynamo-lab scale pcsg/grove-service-0-engine --replicas=2
kubectl -n dynamo-lab get pods -l demo.dynamo/instance=grove-service \
  -L demo.dynamo/component,demo.dynamo/role,grove.io/podcliquescalinggroup-replica-index -w
```

| 组件 | 资源归属 | 扩容前 | 扩容后 |
| --- | --- | --- | --- |
| `gateway`（路由网关） | 独立 `pclq` | 1 Pod | 1 Pod（原地不变） |
| `engine`（跨节点推理引擎） | `pcsg`（1 Leader + 2 Worker） | 1 组 / 3 Pod | 2 组 / 6 Pod |
| 合计 | `pcs` | 4 Pod | 7 Pod |

新增的 3 个 Pod 组编号都是 `1`（新组内部同样遵守 `Leader → Worker` 顺序），原有的 `gateway` 和组 `0` Pod 名字与 AGE 完全不变。

缩回原状：

```bash
kubectl -n dynamo-lab scale pcsg/grove-service-0-engine --replicas=1
```

---

## 4. 实战三：KAI 成组调度三阶段对照（`1 Leader + 2 Worker`）

现在直接沿用同一套有先后依赖的跨节点引擎组——**`1 Leader (100m CPU)` + `2 Worker (各 200m CPU，startsAfter: [leader])`**（整组共需 **500m**），通过 KAI 队列额度与 `worker.minAvailable` 的组合，验证第 1.2 节图中的三阶段对照：

| 阶段 | 队列额度 | `minAvailable`（L + W） | PodGroup `minMember` | 最小需求 | 预期现象 |
| --- | --- | --- | --- | --- | --- |
| A | 400m | `1 + 1` | 2 | 300m | 1 Leader + 1 Worker 获分配并启动，第 2 个 Worker `Pending`（半残占资源） |
| B | 400m | `1 + 2` | 3 | 500m | 3 个 Pod 全部 `Pending`，`PodGroup` 报 `OverLimit` |
| C | 600m | `1 + 2` | 3 | 500m | KAI 一次性分配 3 个节点 → Grove `startsAfter` 按 `Leader → Worker` 启动 |

### 阶段 A：允许部分成员调度（观察半残实例占资源）

📄 本步配置：[queue-400m.yaml](./demo/grove/queue-400m.yaml)、[gang-partial.yaml](./demo/grove/gang-partial.yaml)

```bash
kubectl apply -f demo/grove/queue-400m.yaml
kubectl apply -f demo/grove/gang-partial.yaml
kubectl -n dynamo-lab get pods -l demo.dynamo/instance=grove-gang-partial -o wide -w
```

可以看到 `leader`（100m）和其中 1 个 `worker`（200m）拿到了节点（`NODE` 列有值），并且按 `Leader → Worker` 顺序依次进入 `Running`，占走了 300m 额度；第 2 个 `worker`（200m）因为队列只剩 100m 一直停在 `Pending`。在真实多机大模型推理里，这就是最糟糕的情况：占着几张卡却凑不齐完整模型。

按 `Ctrl+C` 结束观察，**务必先删除阶段 A**，释放 400m 队列额度后再做阶段 B：

```bash
kubectl -n dynamo-lab delete pcs/grove-gang-partial --cascade=foreground --wait=true
```

### 阶段 B：同样 400m 额度，要求整组到齐

[gang-full.yaml](./demo/grove/gang-full.yaml) 只改了一个数字：把 `worker.minAvailable` 从 `1` 改为 `2`（要求整组 `1 Leader + 2 Worker` 全员到齐，`PodGroup.spec.minMember = 3`）。

📄 本步配置：[gang-full.yaml](./demo/grove/gang-full.yaml)

```bash
kubectl apply -f demo/grove/gang-full.yaml
kubectl -n dynamo-lab get pods -l demo.dynamo/instance=grove-gang-full -o wide
kubectl -n dynamo-lab get podgroups.scheduling.run.ai
```

这次 3 个 Pod（1 Leader + 2 Worker）全部是 `Pending`、`NODE` 全为空：队列明明够放 `1 Leader + 1 Worker`（300m），但 KAI 宁可一个都不放。原因记录在 `PodGroup` 的事件里：

```bash
kubectl -n dynamo-lab get events --field-selector involvedObject.kind=PodGroup
```

```text
OverLimit: dynamo-grove-demo quota has reached the allowable limit of CPU cores.
Limit is 0.4 cores, currently 0 cores allocated and workload requested 0.5 cores.
```

KAI 是按整组最小需求 **0.5 核**（`100m + 200m × 2`）来准入的，而不是逐个 Pod 审批。

> 如果看不到 `PodGroup`，或者 Pod 的 `schedulerName` 不是 `kai-scheduler`，说明 Grove 与 KAI 集成有异常，这种 `Pending` 不能算验证成功。

### 阶段 C：队列提额到 600m（观察 KAI + Grove 两段接力）

📄 本步配置：[queue-600m.yaml](./demo/grove/queue-600m.yaml)

```bash
kubectl apply -f demo/grove/queue-600m.yaml
kubectl -n dynamo-lab get pods -l demo.dynamo/instance=grove-gang-full -o wide -w
```

仔细看终端里的两段接力过程：
1. **KAI 先整组放行**：队列额度升至 600m 后，3 个 Pod 的 `NODE` 列**同时**出现节点名；
2. **Grove 再按序启动**：分到节点后，2 个 Worker 先停在 `Init:0/1` 等 Leader（约 15 秒后 Ready），Leader 就绪后 2 个 Worker 同时放行进入 `Running`。

按 `Ctrl+C` 结束观察。

---

## 5. 实战四：放回 Dynamo——用 DGD 跑通指定队列、Grove 组合（`pcsg`）与整组调度

前面三步手写 `PodCliqueSet` 是为了把 Grove 和 KAI 的内部机制拆开看清。真正使用 Dynamo 时，只需要在 `DynamoGraphDeployment`（DGD）里声明几个字段，由 Dynamo Operator 自动生成 `pcs`、`pcsg`、`pclq` 以及指定队列的 KAI `PodGroup`。

先清理前面的 BusyBox 实验，**保留 `dynamo-grove-demo` 队列并先切回 400m 额度**（用于验证 DGD 的整组等待）：

```bash
kubectl -n dynamo-lab delete pcs \
  grove-basic grove-service grove-gang-partial grove-gang-full \
  --ignore-not-found --cascade=foreground --wait=true
kubectl apply -f demo/grove/queue-400m.yaml
```

如果小集群上第 7 期的 `mocker-planner` 还在，也先删掉腾出内存：`kubectl -n dynamo-lab delete dgd mocker-planner --ignore-not-found`。

看 [mocker-grove.yaml](./demo/mocker-grove.yaml) 里的三个关键配置：

```yaml
metadata:
  name: mocker-grove
  annotations:
    nvidia.com/enable-grove: "true"                    # 开启 Grove + KAI
    nvidia.com/kai-scheduler-queue: dynamo-grove-demo  # 显式指定自定义队列（默认是 dynamo）
...
    - name: worker
      type: worker
      replicas: 1
      multinode:
        nodeCount: 3  # 1 个 worker-ldr (Rank 0) + 2 个 worker-wkr (Rank 1/2)
```

整套 DGD 的最小资源需求为：**`Frontend (100m)` + `1 worker-ldr (150m)` + `2 worker-wkr (各 150m)` = `550m` CPU（4 个 Pod）**。虽然 `dynamo.mocker` 本身不执行跨机张量并行，但 Dynamo Operator 对 `NoopBackend` 会完整执行多节点编排翻译，因此在单机无 GPU 上就能把 **`pcsg` 组合 + 自定义队列 + KAI 整组调度 + 整组扩容** 全部跑出来。

### 5.1 400m 队列下提交 DGD：验证自动生成 `pcsg` 与整组等待

📄 本步配置：[mocker-grove.yaml](./demo/mocker-grove.yaml)

```bash
kubectl apply -f demo/mocker-grove.yaml
kubectl -n dynamo-lab get dgd mocker-grove
kubectl -n dynamo-lab get pcs,pcsg,pclq
kubectl -n dynamo-lab get pods -l nvidia.com/dynamo-graph-deployment-name=mocker-grove -o wide
```

不用手写一行 Grove YAML，集群里自动生成了完整的三层资源：

```text
NAME                                 REPLICAS   AVAILABLE   ...
podcliqueset.grove.io/mocker-grove   1          0

NAME                                                REPLICAS   AVAILABLE   ...
podcliquescalinggroup.grove.io/mocker-grove-0-worker   1          0

NAME                                                   MINAVAIL   REPLICAS   READY   SCHEDULED
podclique.grove.io/mocker-grove-0-frontend             1          1          0       0
podclique.grove.io/mocker-grove-0-worker-0-worker-ldr  1          1          0       0
podclique.grove.io/mocker-grove-0-worker-0-worker-wkr  2          2          0       0
```

此时 400m 队列明明够放 Frontend（100m）+ Leader（150m）+ 1 个 Worker（150m），但 **4 个 Pod 全部停在 `Pending`、`NODE` 全为空**！检查调度器、自定义队列与 `PodGroup` 事件：

```bash
kubectl -n dynamo-lab get pods -l nvidia.com/dynamo-graph-deployment-name=mocker-grove \
  -o custom-columns='NAME:.metadata.name,SCHEDULER:.spec.schedulerName,QUEUE:.metadata.labels.kai\.scheduler/queue'
kubectl -n dynamo-lab get podgroups.scheduling.run.ai -o yaml | grep -A8 '^  spec:'
kubectl -n dynamo-lab get events --field-selector involvedObject.kind=PodGroup
```

- 每个 Pod 的调度器都被自动注入为 `kai-scheduler`，队列标签正是我们指定的 **`dynamo-grove-demo`**（若不写 `nvidia.com/kai-scheduler-queue` 注解才会回退到默认队列 `dynamo`；注意 Operator 会校验指定的 `Queue` 必须先存在）；
- `PodGroup` 的 `minMember` 为 **`4`**（1 Frontend + 1 Leader + 2 Worker），事件报 `OverLimit`：整组请求 **0.55 核 > 队列上限 0.4 核**，所以 KAI 拒绝部分放行。

### 5.2 队列提额到 600m：验证整组放行与自动注入拓扑变量

📄 本步配置：[queue-600m.yaml](./demo/grove/queue-600m.yaml)

```bash
kubectl apply -f demo/grove/queue-600m.yaml
kubectl -n dynamo-lab get pods -l nvidia.com/dynamo-graph-deployment-name=mocker-grove -o wide -w
```

队列额度升到 600m 后（≥ 550m），4 个 Pod 的 `NODE` 列**同时**分配到节点，随后全部进入 `Running / Ready`！按 `Ctrl+C` 结束观察。

还可以直接检查 Operator 给多节点角色自动注入的拓扑环境变量（Leader 为 `DYNAMO_RANK=0`，Worker 为 `1` / `2`，并带上 Leader 的 Headless DNS 地址）：

```bash
for p in $(kubectl -n dynamo-lab get pods -l nvidia.com/dynamo-graph-deployment-name=mocker-grove,nvidia.com/dynamo-component=worker -o name); do
  echo "=== $p ==="
  kubectl -n dynamo-lab exec "$p" -- env | grep -E 'DYNAMO_RANK|DYNAMO_LEADER_ADDRESS'
done
```

### 5.3 通过 DGD 整组扩容 `worker`：一次 +3 个 Pod，且不拖垮已有组

**扩容仍然只改 DGD**（把 `worker` 的 `replicas` 从 `1` 改成 `2`，第 7 期的 Planner 自动扩缩容走的也是这条路径）：

```bash
kubectl -n dynamo-lab patch dgd mocker-grove --type=json \
  -p '[{"op":"replace","path":"/spec/components/1/replicas","value":2}]'
kubectl -n dynamo-lab get pcsg,pclq
kubectl -n dynamo-lab get pods -l nvidia.com/dynamo-graph-deployment-name=mocker-grove -o wide
```

观察两个关键现象：
1. **Grove 整组扩容生效**：`pcsg/mocker-grove-0-worker` 的 `REPLICAS` 变成 `2`，集群里**一次性多出 3 个 Pod**——组编号 `1` 的 `1 个 worker-ldr + 2 个 worker-wkr`（而不再是单机模式下的 +1 个 Pod）！
2. **KAI 保护存量、新组独立成组等待**：当前 `dynamo-grove-demo` 队列额度是 600m（组 `0` + Frontend 已占 550m，仅剩 50m < 新组所需的 450m），所以新增的第 2 组作为独立 `ScaleOut PodGroup` **3 个 Pod 一起 `Pending`**，完全不影响已经在运行的组 `0` 和 Frontend！

如果小集群内存充裕（还剩约 1 GiB 可用内存），可以把队列临时提到 1200m，亲眼看第 2 组 3 个 Pod 一次性放行；否则直接缩回 `replicas: 1`，观察组 `1` 的 3 个 Pod 一起回收：

```bash
# （可选，内存充裕时）放开队列额度，让第 2 组整组获分配：
kubectl patch queue dynamo-grove-demo --type=merge \
  -p '{"spec":{"resources":{"cpu":{"quota":1200,"limit":1200}}}}'

# 缩回 1 组（组编号 1 的 1 Leader + 2 Worker 一起回收）：
kubectl -n dynamo-lab patch dgd mocker-grove --type=json \
  -p '[{"op":"replace","path":"/spec/components/1/replicas","value":1}]'
```

> **关于真实多机推理后端的补充**：在真实 GPU 集群上将引擎换成 `vllm` / `sglang` / `trtllm` 后，各角色进程会直接消费 Operator 注入的 `DYNAMO_RANK`、`DYNAMO_LEADER_ADDRESS` 完成跨机通信（TRT-LLM 多机或跨 Pod GMS 模式下 Operator 还会自动写入 Grove `startsAfter` 启动顺序）。详见官方 [Dynamo 多节点编排文档](https://docs.nvidia.com/dynamo/v1.7.0/kubernetes/installation/multinode-orchestration)。

清理本步演示与自定义队列：

```bash
kubectl delete -f demo/mocker-grove.yaml
kubectl delete queues.scheduling.run.ai dynamo-grove-demo dynamo-grove-demo-root --ignore-not-found
```

---

## 系列小结

| 能力 | 解决什么问题 | 本系列的观察 |
| --- | --- | --- |
| KV 感知路由 | 重复前缀不再重复计算 | 同前缀请求集中到同一 Worker |
| PD 分离 | Prefill、Decode 互不干扰 | 两种负载分别压在 P、D 上 |
| KV 交接 | 拆开后的额外开销 | 带宽降为 1/10，TTFT 增加约 706 ms |
| 独立扩容 | 哪里是瓶颈扩哪里 | 加一个 D，吞吐接近翻倍 |
| Planner | 按负载自动扩缩 | 1P1D → 1P2D → 1P1D |
| Grove + KAI | 多 Pod 跨节点实例的编排与调度 | 先后启动依赖、整组扩缩容、资源不足时整组等待 |

Mocker 让我们在没有 GPU 的情况下看清了这些机制的工作方式。数字来自模拟计算，不代表真实硬件性能；在 GPU 环境中，按各期的“补充”部分替换为真实 vLLM 配置即可继续验证。

## 本期配套文件

| 文件 | 用途 |
| --- | --- |
| [demo/grove/](./demo/grove/README.md) | BusyBox 跨节点引擎组（`Leader → Worker → Gateway`）与 KAI 成组调度三阶段对照 |
| [demo/mocker-grove.yaml](./demo/mocker-grove.yaml) | 开启 `nvidia.com/enable-grove`、指定 `dynamo-grove-demo` 队列并配置 `multinode.nodeCount: 3` 的 Mocker DGD |
| [images/grove-hierarchy-startup.png](./images/grove-hierarchy-startup.png) | 原理图 1：Grove 三层结构、先后启动依赖与 LWS 对比 |
| [images/grove-kai-gang-scheduling.png](./images/grove-kai-gang-scheduling.png) | 原理图 2：跨节点引擎组（1L + 2W）KAI 成组调度三阶段对照 |
| [images/grove-dynamo-architecture.png](./images/grove-dynamo-architecture.png) | 原理图 3：Dynamo（Planner / Operator / Grove / KAI）完整协作链路 |
| [images/grove-handdrawn-prompts.json](./images/grove-handdrawn-prompts.json) | 本期三张手绘原理图的生成提示词与尺寸校验记录 |

上一期：[第 7 期 · Planner 自动扩缩容](../07-planner-autoscaling/README.md)
