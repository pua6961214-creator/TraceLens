<div align="center">

# TraceLens

**从构建日志定位 Java 故障，在独立容器里验证修改。**

[![CI](https://github.com/pua6961214-creator/TraceLens/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/pua6961214-creator/TraceLens/actions/workflows/ci.yml)
[![MIT 许可证](https://img.shields.io/badge/license-MIT-078573)](LICENSE)
![Java 21](https://img.shields.io/badge/Java-21-173047)
![Python 3.11](https://img.shields.io/badge/Python-3.11-173047)

[English](README.md) · **简体中文** · [复现示例](examples/README.md) · [架构设计](docs/architecture.md) · [部署指南](docs/deployment.md) · [测试记录](docs/evaluation.md)

</div>

TraceLens 是一个在本机运行的 CI 故障诊断工作台。提交构建日志、Git 变更和可选的测试报告后，可以逐行核对模型引用了什么证据、在哪一步产生分歧、为什么停止调查。另有独立的 Java 修复入口，用预期输出检验对单个 `Main.java` 的修改。

## 第一次修改编译通过了，为什么还要再改一次？

程序调用了不存在的 `oldSum(2, 3)`。第一次修改把调用改成了 `sum(2, 3)`，编译通过，运行结果却是 **−1**。第二次修改把方法里的减法改为加法。经过三次独立容器验证，程序输出了预期的 **5**。[复现这个例子 →](examples/README.md)

[![原始程序编译失败，第一轮修改输出不符，第二轮修改通过验证](docs/images/repair.png)](examples/README.md)

## 快速开始

首次体验只需 **JDK 21 和 Maven 3.9**。第一次构建时 Maven 会联网下载依赖，之后可使用规则模式在本地诊断，无需模型、API 密钥或 Docker。

```sh
git clone https://github.com/pua6961214-creator/TraceLens.git
cd TraceLens
mvn -B clean package
java -jar target/tracelens.jar
```

1. 打开 [127.0.0.1:8787](http://127.0.0.1:8787/)，点击 **新建诊断**。
2. 选择 **规则基线** 和“编译失败 · 解析器方法改名”示例，点击 **开始诊断**。
3. 对照日志第 `L2`、`L5` 行和变更第 `D2` 行，检查方法声明改名后哪个调用点还在使用旧名称。

要体验多模型协作、检索和 Java 修复，请按[完整部署指南](docs/deployment.md)准备 Windows x64、Python 3.11、WSL 2 和 Docker。模型权重通过脚本单独下载。

## 一次诊断是怎样完成的？

| 环节 | 工作台做了什么 | 相关代码 |
| --- | --- | --- |
| 提取证据 | 通过 AgentScope 的只读工具读取日志、代码变更和测试报告，保留行号。 | [Agent.java](src/main/java/dev/tracelens/Agent.java) |
| 对照意见 | 分析员和审查员独立判断，在共享黑板上记录共识、分歧和补查请求。结论收敛、推理停滞或达到四轮上限时停止。 | [PilotPlanner.java](src/main/java/dev/tracelens/PilotPlanner.java) |
| 选择模型 | Python 服务将请求分配给本地 Ministral 与 Qwen 模型，记录备用模型接手情况，并控制每轮上下文长度。 | [pilot.py](python/pilot.py) |
| 检索知识 | 结合关键词与 1024 维 Qwen 向量召回排障笔记，按标题和错误特征重排。向量服务离线时仍可使用关键词。 | [VectorIndex.java](src/main/java/dev/tracelens/VectorIndex.java) |
| 复核结论 | 通过 SSE 实时显示工具调用。报告保留原始引用和规则修正提示，追问时带入近期对话与较早轮次摘要。 | [Web 界面](src/main/resources/static/) |

<details>
<summary>查看一次未达成共识的真实诊断</summary>

![首轮后读取 Git 变更，连续两轮判断和证据未变化，停止重复推理](docs/images/diagnosis.png)

两个角色在四轮后仍有分歧。校验器根据日志与变更行判定为编译错误，执行轨迹保留了双方各轮判断，便于回看。

</details>

## 运行方式

| 版本 | 依赖 | 适合的场景 |
| --- | --- | --- |
| [单机版](docs/deployment.md) | Spring Boot、SQLite | 首次体验、规则诊断、历史任务与回放 |
| [本机双节点](compose.yaml) | MySQL 任务租约、Redis 通知与心跳 | 验证相同请求去重、节点故障接管与断点恢复 |
| [完整环境](docs/deployment.md) | 双节点、Python 路由、四个本地模型服务、独立 Docker 验证进程 | 多角色协作、混合检索、连续追问和修复验证 |

也可使用 [MCP stdio 桥接](mcp/stdio.mjs)访问诊断任务。详见[系统架构](docs/architecture.md)和[开发与测试指南](docs/development.md)。

## 使用边界

- **仅供本机使用。** 工作台没有多租户鉴权，请保留回环地址绑定，并在提交前清除日志与代码中的敏感内容。
- **修复范围有限。** 每次提交一份 Java 源文件和预期标准输出。验证进程先检查原程序，再尝试最多三次单行修改，每次使用禁用网络的临时容器。原仓库保持不变。
- **需要人工复核。** 输出相符只说明本次断言通过。应用补丁前，请检查改动并运行项目自己的测试。[查看实测范围](docs/evaluation.md)

## 许可与致谢

TraceLens 项目代码采用 [MIT 许可证](LICENSE)。第三方依赖及另行下载的模型各自遵循原许可。项目使用 [AgentScope Java](https://github.com/agentscope-ai/agentscope-java)，协作机制与文档编排参考了 [AgentDuet](https://github.com/zhongqi-nku/AgentDuet)。
