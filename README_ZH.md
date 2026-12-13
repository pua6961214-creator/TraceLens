# TraceLens · 构建故障诊断与 Python 修复

[English](README.md) · [操作案例](examples/README.md) · [架构图](docs/architecture.md) · [部署说明](docs/deployment.md) · [评测方法](docs/evaluation.md)

TraceLens 是一个在本机运行的 CI 排障工作台。把失败日志、代码差异和测试报告交给它，可以查看分析员和审查员如何取证、哪些意见有分歧、最终判断引用了哪一行。单文件 Python 程序还可以单独进入修复流程，在 Docker 里运行每个候选版本。

![动态诊断与证据引用](docs/images/diagnosis.png)

## 先跑一个例子

在 Windows 上安装 Python 3.12 和 Python 启动器后，双击 [start.cmd](start.cmd)。首次会创建 .venv 并安装依赖。浏览器打开 [工作台](http://127.0.0.1:8887/) 后，点击「新建诊断」，选择「规则基线」和「Python · 函数改名后仍调用旧名称」，再点击「开始诊断」。

在时间线上展开日志和代码差异。L4 指向未定义的 normalize，D2 显示原声明被删除，D3 显示新名称 clean。可以沿着引用复核调用点。这个例子在没有模型、Docker 和外部数据库时也能运行。用 [stop.cmd](stop.cmd) 关闭托管的单机服务。

也可以在项目根目录用 PowerShell 手动启动前台服务，按 Ctrl+C 退出。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe python/app.py
```

Linux 或 macOS 可用 Python 3.12 创建并激活虚拟环境，执行以下命令。

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python python/app.py
```

## 开启模型与修复

本版后端和任务执行器均使用 Python，无需 JDK 或 Maven。浏览器端保留原有 HTML、CSS 与 JavaScript。单独使用 MCP 桥接器和运行部分联调脚本需要 Node.js 20+。

| 功能 | 启动条件与行为 |
| --- | --- |
| 规则诊断 | 默认用 SQLite 保存任务。日志 L、代码差异 D 和测试报告 T 均保留原始行号，证据不足时返回 unknown。兼容历史编译器和 JDK 错误日志。 |
| 动态协作 | 接入至少一个聊天模型。最多四轮分析与审查，优先选择不同模型。同一模型的两次回答不能形成独立共识。可在时间线展开规则修正记录。 |
| 知识库与追问 | 支持将排障经验保存为条目。开启向量端点后可结合关键词和 1024 维向量检索，端点不可用时仍能进行关键词检索。追问需要聊天模型。 |
| Python 修复 | 需聊天模型、独立验证进程和已加载 Python 镜像的 Docker。在「修复验证」里提交 main.py 源码和预期标准输出，最多尝试三次单行修改，可下载修改后的文件。 |
| 双节点 | [cluster-start.cmd](cluster-start.cmd) 启动两个 Python 服务，共享 MySQL 和 Redis，分别访问 [8891](http://127.0.0.1:8891/) 和 [8892](http://127.0.0.1:8892/)。双节点与单机版的任务记录分开保存。 |

先打开 [服务状态](http://127.0.0.1:8887/api/health) 检查。pilot、embedding 和 repair 分别反映动态协作、向量检索和验证进程的可用性。已有模型在线时可直接复用。需要从头启动模型时，先按[部署指南](docs/deployment.md)准备 Docker。以下命令适用于已在 TraceLensLab 发行版内配置 Docker 的 Windows 主机，模型权重存放在上级目录的 tools 文件夹中。端口已被其他服务占用时请先核对用途。

```powershell
.\setup-model.ps1
wsl.exe -d TraceLensLab -u root --cd "$PWD" --exec docker compose -f compose.models.yaml up -d
wsl.exe -d TraceLensLab -u root --exec docker pull python:3.12-alpine
.\start.ps1 -WithRepair
```

刷新工作台后，可在「修复验证」里运行[示例程序](examples/repair/main.py)。程序最初调用旧函数名，修正后还有减法错误。逐次检查运行结果，预期最终输出为 5。输出匹配只验证这一个输入，采用补丁前仍需做边界测试。停止双节点用 [cluster-stop.cmd](cluster-stop.cmd)，停止验证进程用 [repair-stop.ps1](repair-stop.ps1)。模型服务独立管理。

![单文件 Python 修复和容器验证](docs/images/repair.png)

## 从代码看执行过程

- [FastAPI 入口](python/app.py)负责校验请求、分派任务和 SSE 推送。可在 [API 文档](http://127.0.0.1:8887/docs)查看接口。
- [LangChain 模型适配](python/models.py)使用 ChatOpenAI 调用本地兼容端点。[只读取证工具](python/evidence.py)只访问本次请求中提供的文本。[知识库](python/memory.py)实现 Embeddings 接口。
- [诊断图](python/diagnosis.py)和[修复图](python/repair.py)各自使用 LangGraph StateGraph 做条件分支、循环和终止判断。[存储层](python/store.py)在同一事务中保存事件和下一步状态，恢复时从最近已提交步骤继续。尚未提交的推理或容器调用可能重复。
- [验证进程](python/sandbox_worker.py)从固定目录收发结果，在禁网、非特权、限时限资源的临时容器中验证源码。诊断流程不会执行日志、变更或测试报告中的代码。

## 验证与边界

在已激活的项目环境运行 `python -m pytest -q`。工作台启动后，`node integration.mjs` 可检查幂等、冲突、事件续传和 MCP，`node evaluate.mjs rules` 可核对 12 个标注样例。更多见[开发说明](docs/development.md)和[评测说明](docs/evaluation.md)。

单机与双节点模式均面向可信的本机环境，未实现多租户鉴权。请先脱敏日志与源码，避免把本机端口直接暴露到公网。数据库、检查点、下载的模型、环境变量与运行报告不随源码分发。旧应用的数据不会自动导入新数据库。

## 许可与致谢

项目代码采用 [MIT](LICENSE) 许可。模型与依赖遵循各自许可。双角色协作思路和说明文档布局参考了 [AgentDuet](https://github.com/zhongqi-nku/AgentDuet)。
