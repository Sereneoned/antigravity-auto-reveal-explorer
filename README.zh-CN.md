# Antigravity Auto-Reveal Explorer

简体中文 | [English](./README.md)

![Antigravity Auto-Reveal Explorer 封面](./docs/cover.jpg)

一个极简、**零外部依赖的 Google Antigravity (Windows) 后台 Hooks 插件**：在反重力输出完代码或交付物（`.docx` / `.pdf` / `.xlsx` / `.pptx` / `.png` / `.zip` 等）后，自动在 **Windows 文件资源管理器**中**后台静默打开对应文件夹并多选高亮所有新产出文件**——补齐 Codex 同款“在资源管理器中打开”体验，同时绝不弹窗抢焦点。

![Auto-Reveal Explorer 架构图](./docs/architecture.jpg)

---

## 开发背景与解决的 4 个核心痛点

用过 OpenAI Codex 桌面端的人都知道，它有一个非常顺手的能力：AI 写完文件后可以立刻在文件资源管理器中定位打开。而 **Google Antigravity（反重力）** 虽然生成能力极强，却原生缺少这项顺手的交付体验，导致日常使用反复撞上 4 个痛点：

1. **痛点 1：找文件像寻宝**  
   Antigravity 产出的报告、表格、图片或项目源码经常落在深层工作区、`~/.gemini/antigravity/scratch/<项目名>/` 或桌面子目录里，每次都得手动复制一长串路径再打开资源管理器粘贴定位。
2. **痛点 2：一轮写十几个文件，粗暴弹窗直接炸满桌面**  
   - **解法**：默认 **`on_turn_end` 回合结束汇总模式**，挂载 `PreInvocation` → `PostToolUse` → `Stop` 三大生命周期钩子，整轮写入聚合为一次揭示；跨多个子目录时通过 **`smart_collapse` 智能收敛算法**自动上收至共同项目根（同时严格防止收敛到 `C:\`、家目录或 `scratch` 根目录）。
3. **痛点 3：Python/脚本通过 `run_command` 生成的交付物根本不走 `write_file`**  
   - **解法**：内置 **`transcript_scan.py` 当前回合尾部扫描器**——仅在检测到本轮发生过写/命令活动时，扫描当前回合回复中的 `file:///` 与 Windows 路径，并用文件 `mtime >= turn_started_at` 精确过滤掉只读引用过的旧文件，把脚本产出的 `.docx` / `.pdf` / `.png` / `.zip` 一网打尽。
4. **痛点 4：前台弹窗抢焦点 + Win11 忽略最小化标志导致先弹再缩、窗口大小不一（v1.2.0 彻底解决）**  
   - **解法**：默认启用 **`window_mode: "background_minimized"` 零闪烁后台静默模式 + 统一窗口尺寸**：
     - 若目标文件夹已在资源管理器中打开：直接通过 Windows 内置 **`Shell.Application` COM**（`Document.SelectItem`）在后台原位静默刷新多选高亮，**零窗口闪烁、零层级变动**；
     - 若尚未打开：在调用 `ShellExecuteW` 前先挂载内核级 Win32 **`SetWinEventHook`（`EVENT_OBJECT_CREATE` + `EVENT_OBJECT_SHOW` + `EVENT_SYSTEM_FOREGROUND`）**，在 Windows 11 新建 `CabinetWClass` **尚未绘制到桌面之前**立即施加 `WS_EX_LAYERED (alpha=0)` 全透明隐身 + 关闭 DWM 缩放动画；等 WinUI 3 完整初始化后再按 PerMonitorV2 原生分辨率用 **`SetWindowPlacement`** 写入完全一致的居中窗口尺寸并最小化到任务栏，待确认 `IsIconic` 后再恢复不透明度，彻底杜绝“先弹到桌面再缩下去”和“窗口忽大忽小”；
     - 还支持 **`window_reuse_policy: "single_window"`**：全局只维护 1 个最小化资源管理器窗口，用 `Navigate2` 静默原地切换目录，零新窗口、零任务栏堆积。

---

## 核心特性

- **零外部依赖 & 永不阻塞 Agent**：纯 Python 标准库 + Win32 `ctypes` + Windows 内置 COM，分离进程异步执行，任何异常均安全吞吐，零额外 `pip install`。
- **三种触发模式随时切换**：
  - `on_turn_end`（默认）：回合结束汇总打开一次；
  - `immediate`：每次写入立即打开（带同目录冷却防抖，脚本交付物在回合结束补齐）；
  - `manual`：暂停自动打开，持续记录产出历史，随时一键 `open-last`。
- **三种窗口模式**：
  - `background_minimized`（默认）：最小化静默停靠任务栏，不弹窗、不抢焦点；
  - `background_behind`：在当前活动窗口后方打开，不抢焦点；
  - `foreground`：通过原生 `SHOpenFolderAndSelectItems` 前台弹出。
- **精准范围过滤**：正常放行工作区、桌面/文档及 `antigravity/scratch/<项目名>/`；自动跳过 `brain/<id>/` 内部草稿/Artifact、`.system_generated` 日志、系统临时目录、`.git`、`__pycache__`、`node_modules` 及 Office `~$` 锁文件。
- **自然语言控制 Skill**：直接对反重力说“在资源管理器中打开刚才输出的文件”、“暂停自动打开”或“切回前台弹出模式”即可完成操作。

---

## 一键安装（Windows）

```powershell
git clone https://github.com/Sereneoned/antigravity-auto-reveal-explorer.git
cd antigravity-auto-reveal-explorer
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

*(Gitee 国内镜像：`git clone https://gitee.com/Sereneoned/antigravity-auto-reveal-explorer.git`)*

安装脚本会自动：
1. 将 `plugin/` 同步到 `~/.gemini/config/plugins/auto-reveal-explorer`；
2. 将当前环境 `python.exe` 绝对路径写入已安装的 `hooks.json`；
3. 运行 `doctor` 自检确认 Win32 Shell API 与配置就绪。

> 卸载：`powershell -ExecutionPolicy Bypass -File .\uninstall.ps1`（追加 `-PurgeData` 同时清空配置与历史）。

---

## 常用 CLI 命令

```powershell
$cli = "$env:USERPROFILE\.gemini\config\plugins\auto-reveal-explorer\scripts\auto_reveal_cli.py"

python $cli status                                # 查看当前状态与配置
python $cli mode immediate                        # 切换为每次写入立即打开
python $cli mode on_turn_end                      # 切换回回合结束汇总打开（默认）
python $cli mode manual                           # 仅记录历史，不自动打开
python $cli window-mode background_minimized      # 后台静默最小化到任务栏（默认）
python $cli window-mode background_behind         # 在当前窗口后方打开，不抢焦点
python $cli window-mode foreground                # 前台弹出资源管理器窗口
python $cli reuse-policy single_window            # 全局复用 1 个最小化窗口（Navigate2 静默切目录）
python $cli reuse-policy per_folder               # 按文件夹分别保留窗口（默认，统一尺寸）
python $cli repair-explorer-size                  # 修复 Windows 默认资源管理器保存的异常窗口尺寸
python $cli normalize-windows                     # 一键将当前已打开的最小化资源管理器窗口统一为标准尺寸
python $cli disable                               # 暂停自动打开
python $cli enable                                # 恢复自动打开
python $cli open "C:\path\to\file_or_folder"      # 手动在资源管理器中打开并定位
python $cli open-last                             # 重新打开最近一次输出的文件夹
python $cli open-config                           # 在资源管理器中定位 config.json
python $cli set scope.include_artifacts true      # 允许 Artifact 也触发自动打开
python $cli set multi_folder.max_folders_per_turn 1
python $cli history                               # 查看最近产出历史
python $cli doctor                                # 运行健康自检
```

## 架构一览

```text
plugin/
├── plugin.json                        # Antigravity 插件清单
├── hooks.json                         # PreInvocation / PostToolUse / Stop 生命周期钩子
├── assets/logo.svg                    # 插件图标
├── skills/auto-reveal-explorer/       # 自然语言控制 Skill
└── scripts/
    ├── hook_entry.py                  # 零失败 stdin/stdout JSON 入口（永不阻塞 Agent）
    ├── hook_handler.py                # 回合追踪、实时模式与回合结束汇总路由
    ├── transcript_scan.py             # 当前回合 transcript 尾部扫描（捕获脚本生成交付物）
    ├── path_filter.py                 # file:// 解析、brain/scratch 区分与过滤规则
    ├── grouping.py                    # 同目录合并、交付物优先级与多目录智能收敛
    ├── explorer_win.py                # SetWinEventHook 零闪烁隐身创建 + PerMonitorV2 统一尺寸 SetWindowPlacement + Shell.Application COM + SHOpenFolderAndSelectItems
    ├── state_store.py                 # 按会话隔离的原子状态存储、冷却与历史日志
    ├── config.py                      # 配置加载/深度合并/原子保存
    └── auto_reveal_cli.py             # 命令行控制工具
```

## 运行单元测试

```powershell
python -m unittest discover -s tests -v
```

## 开源协议

MIT — 详见 [LICENSE](./LICENSE)。
