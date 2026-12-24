# GA Harness 桌面版

桌面版使用 Tauri 2 和系统 WebView 显示 React 界面，由 Rust 启动随包附带的 Python 后端。后端监听随机本机端口。关闭主窗口会隐藏到托盘，要结束应用请使用托盘菜单中的“退出”。

## 安装

在 [GitHub Releases](https://github.com/Fwind43/GenericAgent-Harness/releases) 中，选择文件名与当前 Release 版本相符的安装包。下表中的 `<版本>` 省略标签开头的 `v`。同页的 Electron 安装包（Windows 为 `0.1.6-bridge.1`，macOS 和 Linux 为 `0.1.5`）供旧客户端过渡使用。Electron 版已停止维护，源码已从仓库移除；已有 Electron 用户请先看下方的迁移步骤。

| 平台 | 安装包 | 打开方式 |
| --- | --- | --- |
| Windows x64 | `GenericAgent-Harness-<版本>-win-x64.exe` | 运行安装器，选择独立于 Electron 的目录。需要 WebView2。 |
| macOS Apple Silicon | `GenericAgent-Harness-<版本>-mac-arm64.dmg` | 打开磁盘映像，将 `.app` 拖入 Applications。 |
| macOS Intel | `GenericAgent-Harness-<版本>-mac-x64.dmg` | 同上。 |
| Linux x64 | `GenericAgent-Harness-<版本>-linux-x86_64.AppImage` | 为 AppImage 添加执行权限后运行。 |

新安装器、Windows 快捷方式和 macOS 磁盘映像内的应用都使用 `GenericAgent-Harness`。Windows 升级时会按链接目标识别并改名旧的 Tauri 快捷方式。如果正式名称已被 Electron 等其他程序占用，Tauri 快捷方式使用 `GenericAgent-Harness (Tauri)`。在 macOS 手动安装时，若 Applications 中已有同名 Electron 应用，请将新的 `.app` 拷贝到另一个目录，以便迁移时仍可打开旧版。

全新安装可选择已有的 GenericAgent 目录，或使用随包附带的版本。Harness 数据位于当前用户的 Tauri 应用数据目录下的 `data` 中。Windows 默认路径为 `%LOCALAPPDATA%\io.github.fwind43.ga-harness.tauri-preview\data`。

## 从 Electron 迁移

1. 保留原安装和数据，完成正在运行的任务。支持桌面更新的旧壳会先更新至过渡版：Windows 为 Electron `0.1.6-bridge.1`，macOS 和 Linux 为 Electron `0.1.5`。Windows 更新过渡版时会出现安装向导，请依次点“下一步”和“完成”。过渡版检查更新时会选择对应平台的 Tauri 安装包（Windows 读 `tauriMigrationV3`，macOS 和 Linux 读 `tauriMigrationV2`），核对大小和 SHA-256，等待任务空闲并正常停止后端。
2. 要手动交接，请在过渡版的“设置 → 更新”中选择“准备迁移到 Tauri”，再选择“退出并准备迁移”。待 Electron 退出后，安装并打开 Tauri。单独导出清单只用于查看。
3. Tauri 在创建桌面配置和启动后端之前读取 `~/.ga-harness-migration/electron-to-tauri.json`。它先在临时目录复制 Harness 数据，再一次性提交到新的应用数据目录。独立 GenericAgent checkout 会原地复用。位于旧安装内或由旧壳提供的 checkout 会复制，跳过 `mykey.py`、`.git`、`temp` 和 `__pycache__`。请按原有配置流程为复制的 checkout 配置凭据。
4. 在 Tauri 主界面检查会话、插件和 GenericAgent 目录。自动交接时，Windows 单独安装 Tauri：`tauriMigrationV3` 指向免管理员权限的个人安装包 `GenericAgent-Harness-<版本>-win-x64-migration.exe`，默认装到 `%LOCALAPPDATA%\Programs\GenericAgent-Harness`。过渡版从隐藏窗口启动安装器，看不到 UAC 提示，因此不能用常规安装包交接。Windows 的 `v0.1.5` 无法启动交接脚本，所以 `tauriMigrationV2` 不含 Windows，让它先更新到过渡版。macOS 优先使用 Electron 所在目录，无写权限时使用 `~/Applications`。新版交接脚本遇到其他应用占用正式名称时，会改用 `GenericAgent-Harness (Tauri).app`。已发布的 Electron `v0.1.5` 桥接包会把应用拷贝为 `GA Harness Tauri Preview.app`，这个文件名由旧桥接包指定。Linux 使用 `~/Applications/GA-Harness-Tauri.AppImage`。旧启动入口在收到匹配的就绪回执后可转到 Tauri。

### 已有 Tauri 数据、重试和恢复

导入失败时，原生对话框会显示原因。修复路径、权限或空间问题后点“确定”重试，点“取消”退出。遇到已有 Tauri 数据目录时，先选定要使用的那份数据：

- 要保留现有 Tauri 数据，请将对话框列出的交接清单改名备份，再重试启动。
- 要导入 Electron 数据，请退出 Tauri，将对话框列出的整个 Tauri 应用数据目录改名备份，然后重新启动。保留交接清单和备份，直到核对导入结果。
- 要回到 Electron，请先从托盘退出 Tauri，再用 `--stay-electron` 启动原 Electron 程序。它会打开原 Harness 数据。迁移后的两份 Harness 数据分别写入各自目录，共用的外部 GenericAgent checkout 则仍指向同一处。

## 更新

`update.json` 描述共享的 Harness 代码包和 Electron 交接安装包。Tauri 通过 `tauri-latest.json` 检查桌面壳更新，并用内置公钥验证原生更新载荷。历史应用标识 `io.github.fwind43.ga-harness.tauri-preview`、更新地址和平台安装身份用于识别已有安装。

`desktop` 工作流调用 **Desktop (Tauri)** 构建各平台产物。`v*` 标签流程还组装签名更新载荷、`tauri-latest.json`、供旧 Electron 客户端使用的过渡版更新文件（来自 `v0.1.5` 和预发布 `electron-v0.1.6-bridge.1`）以及无头 Linux 包，并创建草稿 Release。签名构建使用 `GAH_TAURI_UPDATER_PUBKEY`、`TAURI_SIGNING_PRIVATE_KEY` 和适用的签名密码。系统代码签名和 macOS 公证独立于 Tauri 更新签名。

## 开发与本地打包

Windows 源码运行需要 Rust stable（MSVC 工具链和 Visual Studio C++ Build Tools）、WebView2、Node.js/npm、Python 3.11+ 及可用的 GenericAgent checkout。在仓库根目录运行：

```powershell
py -3 -m venv .venv
Push-Location frontend
npm.cmd ci
npm.cmd run build
Pop-Location
$env:GAH_TAURI_GA_ROOT = 'C:\path\to\GenericAgent'
cargo run --locked --manifest-path desktop-tauri/Cargo.toml
```

可用 `GAH_TAURI_PYTHON` 选择 Python，`GAH_TAURI_REPO` 选择 Harness 源码目录，`GAH_TAURI_HOME` 选择开发用 Harness 数据目录。交接导入使用安装版的默认路径，启动迁移前请清除开发用目录覆盖。

本地打包先构建共享 Web 前端，在仓库根目录运行 `node desktop-tauri/scripts/prepare.mjs`，再进入 `desktop-tauri` 运行 `node scripts/bundle-config.mjs`。Windows 使用 `npx --yes @tauri-apps/cli@2 build --config .bundle-config.json --bundles nsis -- --locked`，macOS 使用 `--bundles app,dmg`，Linux 使用 `--bundles appimage`。安装包在 Cargo 目标目录的 `release/bundle` 下。
