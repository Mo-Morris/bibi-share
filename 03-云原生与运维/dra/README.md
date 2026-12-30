# AI Infra：Kubernetes DRA 来了，Device Plugin 申请显卡的方式过时了？

[返回云原生与运维](../README.md)

假设一个推理任务需要一张显存至少 80 GB 的 GPU。集群里既有 40 GB 的 A100，也有 80 GB 的 A100 和 H100。只写 `nvidia.com/gpu: 1`，调度器怎么知道哪张卡能装下模型？

用 Device Plugin 时，可以给符合条件的节点打标签，再用 `nodeSelector` 限定节点。用 DRA（Dynamic Resource Allocation，动态资源分配）时，可以把显存要求直接写进申请，让调度器按驱动公布的设备信息选卡。

## GPU 由谁来选

### Device Plugin 模式下，调度器选节点，kubelet 选卡

在容器的资源限制里写明 GPU 数量。调度器根据节点可分配的资源选择节点，节点上的 kubelet 再选定具体设备。

```yaml
# Pod.spec.containers[] 中的配置
resources:
  limits:
    nvidia.com/gpu: 1
```

![Device Plugin 注册并上报设备，调度器选节点。kubelet 筛选空闲健康的 GPU，可向插件征求推荐，选定后调用 Allocate 获取容器配置。](./插图/01-Device-Plugin-节点选卡.png)

### Device Plugin 模式下，GPU 怎么接入容器

1. NVIDIA Device Plugin 按默认的 `envvar` [策略](https://github.com/NVIDIA/k8s-device-plugin#configuration-option-details)，在 `Allocate` 响应中用 `NVIDIA_VISIBLE_DEVICES` 返回 GPU UUID。
2. kubelet 通过 CRI 把环境变量交给 containerd。
3. [NVIDIA Container Runtime](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/arch-overview.html#the-nvidia-container-runtime) 在传统模式下添加 `prestart` [钩子](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/arch-overview.html#the-nvidia-container-runtime-hook)。
4. `runc` 执行钩子，钩子调用 [`nvidia-container-cli`](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/arch-overview.html#the-nvidia-container-library-and-cli) 接入设备和驱动库。

![传统模式下，NVIDIA Container Runtime 通过启动钩子接入 GPU](./插图/02a-NVIDIA-Container-Runtime.png)

### DRA 在调度时就选定具体设备

1. 驱动通过 `ResourceSlice` 发布设备清单，包括型号、显存等信息。
2. 用户在 `ResourceClaim` 里指定设备类（`DeviceClass`）、数量和筛选条件，Pod 引用这份申请。
3. 调度器为 Pod 选择节点和满足条件的设备，把分配结果写入 Claim。kubelet 再请驱动准备设备。

![DRA 调度器根据 ResourceClaim 的要求匹配 ResourceSlice，并将选中的设备写入分配结果](./插图/02-DRA.png)

**ResourceSlice 什么时候更新**

![NVIDIA DRA 驱动发现 GPU 和更新 ResourceSlice 的时机](./插图/03a-ResourceSlice更新机制.png)

### CDI 怎么让容器用上选中的 GPU

CDI（Container Device Interface）用配置文件描述设备文件、挂载和环境变量。

![Kubernetes 1.35 中的 CDI 设备传递流程。containerd 从 1.7.2 起支持 CDIDevices 字段，2.0 起默认启用 CDI。](./插图/03-CDI-Kubernetes-1.35.png)

- **NVIDIA DRA 驱动** 在 `NodePrepareResources` 阶段生成 CDI 配置文件，返回设备名。
- **kubelet** 通过 CRI 的 `CDIDevices` 字段传递设备名。
- **containerd** 按设备名查找 CDI 配置，将 GPU 接入容器。

## 八个 GPU 申请场景

演示集群的四个节点各有 8 张模拟 GPU。A 是 A100 40 GB，B 是 A100 80 GB，C 是 H100 80 GB，D 是 H200 141 GB。下文假设各节点的 GPU 均空闲，其他调度条件也满足，只有同 NUMA 的例子会先占用部分设备。

![八个 GPU 申请场景的关键配置、候选节点和操作顺序](./插图/04-DRA-GPU申请全景图-视频分析与推理服务.png)

下面用 `resource.k8s.io/v1` 展示关键配置。设备类名、属性和容量字段以集群实际发布的内容为准，可用 `kubectl get deviceclass` 和 `kubectl get resourceslices -o yaml` 查看。

### 1. 按数量申请 GPU

下面的 Claim 申请一张整卡，A、B、C、D 都符合要求。把 `count` 改为 `2` 就能在同一节点申请两张卡。

```yaml
apiVersion: resource.k8s.io/v1
kind: ResourceClaim
metadata:
  name: gpu-any
spec:
  devices:
    requests:
      - name: full-gpu
        exactly:
          deviceClassName: gpu.nvidia.com
          allocationMode: ExactCount
          count: 1
```

Pod 用 `resourceClaimName` 指向上面的申请，容器通过 Pod 内的别名 `gpu` 使用它。

```yaml
# Pod.spec 片段
resourceClaims:
  - name: gpu
    resourceClaimName: gpu-any
containers:
  - name: inference
    resources:
      claims: [{name: gpu}]
```

### 2. 多副本服务为每个 Pod 申请一张卡

Deployment 的两个副本引用同一个 [ResourceClaimTemplate](https://kubernetes.io/docs/reference/kubernetes-api/resource/resource-claim-template-v1/)。Kubernetes 为每个 Pod 创建一份独立的 Claim，各申请一张 GPU。

```yaml
apiVersion: resource.k8s.io/v1
kind: ResourceClaimTemplate
metadata:
  name: gpu-per-pod
spec:
  metadata:
    labels: {app: gpu-template-demo}
  spec:
    devices:
      requests:
        - name: full-gpu
          exactly: {deviceClassName: gpu.nvidia.com, count: 1}
---
# Deployment.spec.template.spec
resourceClaims:
  - name: gpu
    resourceClaimTemplateName: gpu-per-pod
```

容器仍然通过 `resources.claims` 引用别名 `gpu`。扩容时，新 Pod 会得到自己的 Claim。

### 3. 大模型推理要求单卡显存至少 80 GB

在第一个示例的 `exactly` 下加入 `selectors`。这里的 `80G` 表示十进制的 80 GB。B、C、D 符合要求，A 即使有两张空闲的 40 GB 卡也无法满足单卡要求。

```yaml
selectors:
  - cel:
      expression: >-
        'memory' in device.capacity['gpu.nvidia.com'] &&
        device.capacity['gpu.nvidia.com'].memory.compareTo(quantity("80G")) >= 0
```

### 4. 兼容性测试指定 A100

只看 `productName`，不限制显存。A、B 都符合要求。

```yaml
selectors:
  - cel:
      expression: >-
        'productName' in device.attributes['gpu.nvidia.com'] &&
        device.attributes['gpu.nvidia.com'].productName.lowerAscii().contains('a100')
```

### 5. 模型回归测试要求 A100 且显存至少 80 GB

同一个请求中的两个选择条件必须由同一张卡满足。A 的显存不够，C、D 的型号不符，只剩 B。

```yaml
selectors:
  - cel:
      expression: >-
        'productName' in device.attributes['gpu.nvidia.com'] &&
        device.attributes['gpu.nvidia.com'].productName.lowerAscii().contains('a100')
  - cel:
      expression: >-
        'memory' in device.capacity['gpu.nvidia.com'] &&
        device.capacity['gpu.nvidia.com'].memory.compareTo(quantity("80G")) >= 0
```

### 6. 视频分析需要同一 NUMA 域的两张 GPU

两张 GPU 共用 CPU 解码后的视频帧，一张做目标检测，一张做行为识别。

在 `ResourceClaim.spec.devices` 下同时写入双卡请求和配对约束。

```yaml
requests:
  - name: pair
    exactly: {deviceClassName: gpu.nvidia.com, count: 2}
constraints:
  - requests: ["pair"]
    matchAttribute: gpu.nvidia.com/numa
```

[`matchAttribute`](https://kubernetes.io/docs/reference/kubernetes-api/resource/resource-claim-v1/#DeviceConstraint) 要求两张卡的指定属性值相同。

| `matchAttribute` | 配对要求 |
| --- | --- |
| `gpu.nvidia.com/numa` | 同一 NUMA 域 |
| `gpu.nvidia.com/productName` | 同型号 |
| `gpu.nvidia.com/architecture` | 同架构 |
| `gpu.nvidia.com/cudaComputeCapability` | CUDA 计算能力相同 |
| `resource.kubernetes.io/pcieRoot` | 同一 PCIe 根复合体 |

演示时把任务固定在 B，先占用六张卡，只留下 NUMA 0 的 `gpu-0` 和 NUMA 1 的 `gpu-4`。普通双卡请求可以运行，加上同 NUMA 约束后，Pod 就会停在 `Pending`。释放占位卡后，原来的 Pod 自动启动，拿到了同属 NUMA 0 的 `gpu-0` 和 `gpu-1`。

### 7. 实时双语字幕的两个容器共用一张 GPU

直播里的双语字幕通常要经过两步。这里让 `asr` 容器把语音转成文字，再由 `translator` 容器翻译。两个模型都用 GPU 推理，如果一张卡能装下两个模型，速度也跟得上直播，就可以共用这张卡。

在 [Device Plugin](https://kubernetes.io/docs/concepts/extend-kubernetes/compute-storage-net/device-plugins/) 默认的整卡独占模式下，两个容器各写一行 `nvidia.com/gpu: 1`，就得占两张卡。

用 DRA 时，只申请一张卡，让两个容器通过别名 `gpu` 引用同一份 Claim 就行。它们都能访问这张卡，显存和算力不会自动平分。

```yaml
# ResourceClaim.spec.devices
requests:
  - name: full-gpu
    exactly: {deviceClassName: gpu.nvidia.com, allocationMode: ExactCount, count: 1}
---
# Pod.spec
resourceClaims:
  - name: gpu
    resourceClaimName: gpu-shared
containers:
  - name: asr
    resources:
      claims: [{name: gpu}]
  - name: translator
    resources:
      claims: [{name: gpu}]
```

分别在两个容器里运行 `nvidia-smi -L`，可以看到相同的 GPU UUID。

### 8. 推理服务优先申请 H200，备选 H100

推理服务只需一张卡。通过 [`firstAvailable`](https://v1-35.docs.kubernetes.io/docs/concepts/scheduling-eviction/dynamic-resource-allocation/#prioritized-list) 优先申请显存更大的 H200，H200 不可用时再申请 H100。

```yaml
requests:
  - name: inference
    firstAvailable:
      - name: h200
        deviceClassName: gpu.nvidia.com
        count: 1
        selectors:
          - cel:
              expression: device.attributes['gpu.nvidia.com'].productName.contains('H200')
      - name: h100
        deviceClassName: gpu.nvidia.com
        count: 1
        selectors:
          - cel:
              expression: device.attributes['gpu.nvidia.com'].productName.contains('H100')
```

查看 Claim 的 `status.allocation.devices.results[].request`，可以判断调度器选中了哪个子请求。

## 怎么核对分配结果

在已经运行的 Pod 上，可以沿着 Claim、ResourceSlice、容器这三个位置核对同一张卡。

1. 运行 `kubectl get resourceclaim <申请名> -o yaml`，记下 `status.allocation.devices.results` 中的 `driver`、`pool` 和 `device`。
2. 运行 `kubectl get resourceslices -o yaml`，用这三个值匹配 `spec.driver`、`spec.pool.name` 和 `spec.devices[].name`，读取对应设备的 `attributes.uuid.string`。不同节点可能都有名为 `gpu-0` 的卡，所以要一起核对驱动和资源池。
3. 如果容器提供 `nvidia-smi`，在管理终端运行 `kubectl exec <Pod名> -c <容器名> -- nvidia-smi -L`，对照输出的 UUID。

## Device Plugin 过时了吗？

只按数量申请 GPU，或者已有节点标签能准确表达需求时，Device Plugin 依然适用。需要按单卡显存、型号或设备之间的拓扑关系选卡时，DRA 能让调度器直接检查这些条件。

## 参考资料

- [Kubernetes ResourceClaim 的请求与设备约束](https://kubernetes.io/docs/reference/kubernetes-api/resource/resource-claim-v1/)
- [Kubernetes Pod 中的资源申请与容器引用](https://kubernetes.io/docs/reference/kubernetes-api/core/pod-v1/)
- [Kubernetes 在多种 GPU 的集群中使用节点标签](https://kubernetes.io/docs/tasks/manage-gpus/scheduling-gpus/#manage-clusters-with-different-types-of-gpus)
- [Kubernetes Device Plugin 工作流程](https://kubernetes.io/docs/concepts/extend-kubernetes/compute-storage-net/device-plugins/)
- [Kubernetes DRA 分配流程](https://kubernetes.io/docs/concepts/resource-management/dynamic-resource-allocation/how-dra-works/)
- [CDI 规范与 containerEdits 字段](https://github.com/cncf-tags/container-device-interface/blob/main/SPEC.md)
- [NVIDIA DRA 驱动准备 GPU 与生成 CDI 配置的流程](https://dra-driver-nvidia-gpu.sigs.k8s.io/docs/concepts/gpu-allocation/#how-scheduling-works)
- [NVIDIA Container Toolkit 的 CDI 支持](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/cdi-support.html)
- [Kubernetes ResourceSlice 字段与更新规则](https://kubernetes.io/docs/reference/kubernetes-api/resource/resource-slice-v1/)
- [NVIDIA ResourceSlice 设备属性与容量](https://dra-driver-nvidia-gpu.sigs.k8s.io/docs/reference/resourceslice-attributes/)
- [NVIDIA GPU Operator 对比 DRA 和 Device Plugin](https://docs.nvidia.com/datacenter/cloud-native/gpu-operator/latest/dra-intro-install.html)
