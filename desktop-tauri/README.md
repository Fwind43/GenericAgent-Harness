# GA Harness Tauri 预览

实验性的 Rust/Tauri 2 桌面壳。保留现有 Python 后端和 React 界面；Windows 上通过系统 WebView2 显示，不启动 Electron。实验不改变正式桌面入口或打包流程。

## 在 Windows 试跑

需要 Rust stable（MSVC 工具链、Visual Studio C++ Build Tools）、WebView2、Node.js/npm 和 Python 3.11+。准备一个已有 Python 依赖和 `mykey.py` 的 GenericAgent checkout。建议使用单独的 GA checkout：Tauri 默认隔离 Harness 数据，但共享 checkout 的 `mykey.py` 等文件仍由原有后端使用。

在仓库根目录的 PowerShell 执行：

```powershell
# 已有 .venv 或已构建 Web UI 时，可跳过对应步骤。
py -3 -m venv .venv
Push-Location frontend
npm.cmd ci
npm.cmd run build
Pop-Location

$env:GAH_TAURI_GA_ROOT = 'C:\path\to\GenericAgent'
cargo run --locked --manifest-path desktop-tauri/Cargo.toml
```

`GAH_TAURI_PYTHON` 可指定其他 Python，`GAH_TAURI_REPO` 可指定对应 Harness 源码目录，`GAH_TAURI_HOME` 可指定单独的 Harness 数据目录。默认启动数据在 `%LOCALAPPDATA%\io.github.fwind43.ga-harness.tauri-preview` 下（后端日志为 `logs\backend.log`）。后端监听随机本机端口，不占用现有服务端口。关闭窗口会隐藏到托盘；通过托盘菜单“退出”结束应用。

## 安装包

在 GitHub Actions 手动运行 **Desktop (Tauri Preview)**，可取得 Windows x64 NSIS、macOS arm64/x64 DMG 和 Linux x64 AppImage。安装包内含独立 Python、Harness、Web 界面和固定版本的 GenericAgent。首次启动可选择已有 GenericAgent 目录，或安装随包附带的副本。Tauri 使用独立的应用数据目录，选择同一 GenericAgent checkout 时会共享该目录内的配置。

本地打包先构建共享 Web 前端，再从仓库根目录执行 `node desktop/scripts/prepare.mjs`。进入 `desktop-tauri` 后执行 `node scripts/bundle-config.mjs`，再运行 `npx --yes @tauri-apps/cli@2 build --config .bundle-config.json --bundles nsis -- --locked`。macOS 使用 `--bundles app,dmg`，Linux 使用 `--bundles appimage`。产物位于 `target` 的 `release/bundle` 下。

## 从 Electron 迁移

请按[过渡版迁移步骤](../desktop/README.md#tauri-migration-handoff)退出 Electron，再打开 Tauri 安装版。Tauri 在启动后端前读取待处理的交接清单。导入只适用于尚无 Tauri 数据目录的环境。遇到错误时，启动页会显示原因，原 Harness 数据仍可用 Electron 打开。

## 更新和桌面集成

Tauri 沿用 `update.json` 和 Harness 代码包。启动阶段优先读取已暂存的新版本，失败时尝试随壳版本。整包更新由 Tauri 验证原生签名。要生成整包更新，在 `v*` 标签上启用工作流的 `sign_updater`，并配置公开变量 `GAH_TAURI_UPDATER_PUBKEY`、签名密钥 `TAURI_SIGNING_PRIVATE_KEY` 及适用的密码。按工作流日志列出的文件名，将对应签名载荷和 `tauri-latest.json` 附到标签 Release。签名用于原生更新验证，操作系统签名和公证仍按各平台流程处理。

Web 界面继续通过 `gahDesktop` 调用托盘、全局快捷键、通知、开机启动、桌面岛和插件窗口。该分支的移植变更处于源码阶段。各平台打包、首次安装、更新行为以及与 Electron 的同负载性能仍待验证。
