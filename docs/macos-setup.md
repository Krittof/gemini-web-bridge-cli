# macOS 安装与使用（社区补充）

上游 `Install.ps1` / `*.cmd` / `Start-*.ps1` 只支持 Windows（依赖 `WS_EX_TOOLWINDOW` 隐身窗口、`msedge.exe`、PowerShell）。本目录提供等价的 macOS 启动脚本，桥接服务、CLI、扩展、TUI 全部可直接工作，只有两点差异：

- 浏览器改为 **Google Chrome**（`/Applications/Google Chrome.app`），用独立 `--user-data-dir` 隔离登录态。
- **扩展自动加载**：Chrome 137+ 会直接忽略 `--load-extension`（日志里是 `--load-extension is not allowed in Google Chrome, ignoring.`），所以不再依赖手动「加载已解压的扩展程序」。`scripts/macos/load-extension.py` 会以 `--enable-unsafe-extension-debugging --remote-debugging-pipe` 启动 Chrome，再通过 CDP 的 `Extensions.loadUnpacked` 把 `extension/` 装进这个专用 profile。
- `/browser`（显示/隐藏窗口）在 macOS 上通过 AppleScript + System Events 实现，首次使用系统可能弹「终端/你的终端 App 想要控制 System Events」的授权框，允许即可；没有权限时 `/browser` 会提示失败。

## 1. 安装

```bash
git clone https://github.com/Krittof/gemini-web-bridge-cli.git
cd gemini-web-bridge-cli
uv venv --python 3.12 venv
uv pip install --python venv/bin/python -r requirements.txt pygments
cp -n config.example.json config.json
```

> 系统自带的 `python3`（3.9）不满足要求（需 3.10+），请用 `uv`（已装）或 `brew install python@3.12`。

## 2. 一键启动

```bash
./gemini-web          # = scripts/macos/gemini-web.sh all
```

它会：生成/复用 `secrets.json` 与 `extension/src/shared/bridge-bootstrap.js` → 启动桥接服务（`127.0.0.1:18765`）→ 用独立 profile 启动 Chrome → 启动 TUI CLI；CLI 退出时自动关掉桥接与专用 Chrome。

子命令：

| 命令 | 作用 |
| --- | --- |
| `./gemini-web` | 全流程（桥接 + Chrome + CLI） |
| `./gemini-web cli` | 仅 CLI（桥接未启动则自动拉起，Chrome 也一并启动） |
| `./gemini-web server` | 仅前台运行桥接服务 |
| `./gemini-web login` | 用**不带调试参数**的普通 Chrome 打开 Gemini，专门用来登录 |
| `./gemini-web browser` | 仅启动专用 Chrome（`profiles/<active>`） |
| `./gemini-web status` | 打印 `/api/health` |
| `./gemini-web stop` | 停止桥接 + 专用 Chrome |

环境变量：`GWB_KEEP=1`（CLI 退出后不清理进程）、`GWB_CHROME=<Chrome 可执行文件路径>`。

## 3. 首次登录（重要：登录要走 login 模式）

Chrome 137+ 忽略 `--load-extension`，所以扩展只能靠 CDP 注入，而注入必须带 `--remote-debugging-pipe`。**Google 会拒绝在开了远程调试的浏览器里发起新登录**（报「此浏览器或应用可能不安全」）。因此登录和日常使用分两步：

```bash
# 1) 登录（不带任何调试参数，Google 不会拦）
./gemini-web login
#    → 在弹窗里登录 Google，确认能打开 Gemini
#    → 完全退出该 Chrome（Cmd+Q）

# 2) 正常使用（自动注入扩展）
./gemini-web
```

登录态保存在 `profiles/<active>/`，之后不用再登录。`./gemini-web status` 里 `"extension_connected":true` 即成功。

> 想彻底避开 CDP（也就不会出现登录被拒）：在 `chrome://extensions` 打开开发者模式 → **加载已解压的扩展程序** → 选 `extension/`，装一次即可持久化。之后启动脚本检测到扩展已安装，就会用**不带任何调试参数**的普通 Chrome 启动（`GWB_CDP=1` 可强制走 CDP 注入）。

> 扩展依赖 `extension/src/shared/bridge-bootstrap.js` 里的 ws 地址与 token；该文件由启动脚本在每次启动时自动重写，**不要提交**（已在 `.gitignore`）。
> 手动兜底：若自动加载失败（看 `logs/load-extension.log`），仍可在 Chrome 里打开 `chrome://extensions` → 开发者模式 → 加载已解压的扩展程序 → 选 `extension/`。

## 3.5 用「你日常的 Chrome」而不是专用 profile（可选）

默认会开一个**独立**的 Chrome（`--user-data-dir=profiles/<active>`），目的是：

- 不污染你日常 Chrome 的标签页/登录态/扩展；
- 每个 Google 账号一个目录，登录态与 MCP 绑定互不影响（多账号隔离）。

如果你就是想让它跑在你平时那个 Chrome 上（已登录、已有书签/密码/扩展）：

```bash
# 1) 先完全退出日常 Chrome（Cmd+Q；不是只关窗口）
# 2) 共享模式启动
GWB_DAILY_CHROME=1 ./gemini-web
```

- 等价写法：`GWB_PROFILE_DIR="$HOME/Library/Application Support/Google/Chrome" ./gemini-web`（也可以指向某个账号目录，如 `.../Chrome/Profile 1`）。
- 共享模式下退出 CLI **不会**关闭你日常的 Chrome；`/browser` 仍可用。
- 扩展会被装进日常 profile（一次即可），代价是失去上面的隔离；介意的话把 `GWB_DAILY_CHROME` 去掉就回到专用 profile。
- 日常 Chrome 正在运行时脚本会直接报错让你先退出（否则 Chrome 会把参数转发给已有实例，扩展注入失败）。

## 4. 使用

与 Windows 完全一致：`/browser`（macOS 上仅提示不支持隐身，可忽略）、`/ui`、`/web`、`@file:`、`/goal` 等。

伴生小窗：CLI 内输 `/ui`，浏览器访问 `http://127.0.0.1:18765`。

## 5. 已知问题

- `pytest`：`tests/test_bridge.py::test_bridge_api_and_mock_extension_e2e` 在上游失败（断言 `prefixConfig.apply is True`，但 `config.example.json` / 代码默认 `mcp_prefix.mode = "manual"`）。属上游用例与默认配置不一致，与平台无关；其余 14 个用例通过。
- `/browser show|hide` 已支持 macOS（AppleScript），但 `/api/profiles/switch` 的自动拉起（调用 `Switch-Profile.ps1`）仍仅 Windows；切换账号请改 `config.json` 的 `profiles.active` 后 `./gemini-web stop && ./gemini-web`。
- **登录提示「此浏览器或应用可能不安全」**：因为当前窗口是用 `--remote-debugging-pipe` 启动的。用 `./gemini-web login` 在普通窗口登录，之后再用 `./gemini-web`。
- 若 `/browser` 报 `Not authorized to send Apple events`，去「系统设置 → 隐私与安全性 → 自动化」给你的终端 App 勾选 System Events / 辅助功能。
- 排查：`logs/load-extension.log`（扩展装载）、`logs/chrome.log`（Chrome 输出）、`logs/server-run.log`（桥接）。
