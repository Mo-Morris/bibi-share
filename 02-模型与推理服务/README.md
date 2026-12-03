# 模型与推理服务

[返回知识首页](../README.md)

模型基础、推理部署，以及统一模型调用与路由。

## 专题目录

| 专题 | 内容与状态 |
| --- | --- |
| [大模型并行推理](./llm-parallel-inference/README.md) | 图解 TP、PP、DP、EP、CP 及其组合，附字幕、配图和可编辑画布 |
| [Dynamo：用 Mocker 模拟 vLLM](./dynamo/README.md) | 8 期系列（环境搭建 + 7 个特性），无 GPU 实践 KV 路由、PD 分离、KV 交接、独立扩容与 Planner 自动扩缩容，附本地实测数据；用 BusyBox 演示 Grove 整组扩缩容与 KAI 成组调度，并通过 DGD 自动生成 Grove 资源；补充原生 vLLM 与 Dynamo 的 PD 对照 |
| [DeepSeek R1 部署](./deepseek-r1-deploy/README.md) | 671B 模型的多机部署 |
| [FLUX.1-dev 部署](./flux-1-dev-deploy/README.md) | 图像生成模型的部署与接口测试 |
| [Qwen Image Edit 部署](./qwen-image-edit-2509-deploy/README.md) | 图像编辑模型的部署与接口测试 |
| [LiteLLM](./litellm/README.md) | 模型网关的路由与回退策略 |
| [Bifrost](./bifrost/README.md) | 网关部署、路由实战与模拟服务 |
