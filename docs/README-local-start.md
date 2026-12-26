# 在 Windows 本地启动 DSA

## 启动 Web 工作台

在仓库根目录（含 `main.py`）打开 PowerShell，使用项目的 Python 虚拟环境启动。

```powershell
.venv/Scripts/python.exe main.py --serve-only --host 127.0.0.1 --port 8000
```

看到终端输出 `Application startup complete` 后，保留该窗口并在浏览器打开 [Web 工作台](http://127.0.0.1:8000/)。服务会托管已构建的前端页面，一个终端即可运行。启动时会恢复已启用的定时任务，个股分析可在工作台手动触发。

在另一个 PowerShell 窗口检查服务，预期输出 `ok`。

```powershell
(Invoke-RestMethod -Uri 'http://127.0.0.1:8000/api/health').status
```

在启动窗口按 **Ctrl+C** 停止服务。需要重启时，停止后重新执行启动命令。

## 首次准备环境

如果还没有 `.venv`，请使用 Python 3.10 或更高版本，在仓库根目录执行以下命令。

```powershell
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
if (-not (Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
```

使用 AI 分析前，请按 [LLM 配置指南](LLM_CONFIG_GUIDE.md) 在 `.env` 中配置一个模型渠道。

## 首页提示前端尚未构建

启动时默认会按需构建前端。如果自动构建失败，或首页提示前端尚未构建，请安装满足 [前端版本要求](../apps/dsa-web/package.json) 的 Node.js 和 npm。停止服务后，在仓库根目录执行以下命令，再重新启动。

```powershell
npm.cmd --prefix apps/dsa-web ci
if ($LASTEXITCODE -eq 0) { npm.cmd --prefix apps/dsa-web run build }
```

其他本地配置与部署方式见 [完整配置与部署指南](full-guide.md)。
