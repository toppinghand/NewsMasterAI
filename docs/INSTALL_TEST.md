# Windows 干净安装与脚本黑盒验收

2026-12-01 北京时间 23:55 至 23:59，在同一台 Windows 机器上的独立临时目录完成。目录名包含空格。复制当时工作树中的 60 项运行源码、脚本、锁文件和前端资源，创建仅存在于临时目录的本地 Git 检出。初始目录没有虚拟环境、node_modules、构建产物、新闻数据库或私有配置。

测试使用 Windows PowerShell **5.1.26100.9818**、独立 CPython **3.11.16**、SQLite **3.53.1**、Node **24.19.0** 和 npm **11.17.0**。每个 PowerShell 脚本均在 `powershell.exe -NoLogo -NoProfile -NonInteractive` 中调用，进程使用独立数据目录，监听 `127.0.0.1:12507`。调度关闭，OpenAI、Bark 和外部心跳凭据为空，私有环境文件指向测试专属的不存在路径。

| 实际操作 | 结果 |
| --- | --- |
| `setup.ps1 -PythonPath <独立Python> -NpmPath <npm.cmd>` | **65.03 秒，退出码 0**。从零创建 venv，安装锁定的 Python 依赖，执行 npm ci、TypeScript 类型检查和 Vite 生产构建，初始化数据库。此时运行 status 返回 running=false、ready=false。 |
| `start.ps1`、`status.ps1` | **3.33 秒启动成功**。状态返回 running=true、ready=true；真实 HTTP 首页包含 React 挂载节点，健康端点可用。API 同时确认模型及通知开关关闭、无凭据、采集文章数为 0。 |
| `backup.ps1` | **1.39 秒**。从运行中实例创建第一份保护快照，快照包含测试用户偏好。 |
| `restore.ps1 -BackupFile <已创建快照> -Confirm:$false` | **7.09 秒**。先更改测试偏好，再还原。脚本校验备份、停止实例、额外备份、恢复并按原状态重启。HTTP 读取偏好恢复至备份点，外发保持关闭。 |
| `update.ps1` | **28.67 秒**。对本地版本执行备份、安装和重新构建，服务重启，偏好保留。此时共有三份快照，运行库 `PRAGMA quick_check` 返回 `ok`。 |
| `update.ps1 -Revision <已验证的本地新提交>` | **30.73 秒**。额外使用验收期间工作树新修改的三个源文件建立快进提交，验证 Git HEAD 实际更新，第四份快照存在，服务与用户偏好正常。两个 Git 提交仅在临时仓库存在。 |
| `stop.ps1`、`status.ps1` | 两轮流程均退出码 0。最终 running=false、ready=false，Windows 本机监听表中该测试端口的监听数为 0。 |

四个依赖安装、构建、恢复与更新验证点均使用真实本地工具，下载范围为项目安装所需软件包。测试没有注册 Windows 计划任务，没有调用付费模型、Bark 或生产新闻源。完成后核对临时目录绝对路径、停止状态和端口释放，将仅此一次测试目录移至 Windows 回收站，原位置已不存在。未清空系统回收站或改动生产数据库。

