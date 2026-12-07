# 造趣工作室 Windows 桌面 MVP

这版包含 Windows 桌面窗口和可执行的本地开发流程。运行界面和交互原型演示分开，示例任务不会进入真实任务队列。

## 第一次启动

1. 在 Windows 装好 Python 3.11 或 3.12、Git、已登录的 Codex CLI、Cocos Creator 3.8，以及 Microsoft Edge WebView2 Runtime。确认新开的终端能运行 `git --version` 和 `codex --version`。
2. 解压后双击 `Start-Studio.cmd`。首次运行会建立虚拟环境并下载桌面组件和 Chromium。
3. 进入「环境与目录」，填写项目根目录、游戏项目 Git 仓库地址、Cocos 2D 模板目录和 `CocosCreator.exe` 的完整路径。模板要有 `assets` 和已保存的入口场景。把可用素材放在模板项目里。关卡、动效和音效参考库可按需选择本机目录。
4. 点「手动新建」。可以填入已有 Markdown PRD，也可以给一句话方向，让本机 Codex 拟定。核对玩法输入后提交。
5. 在项目的「UI 设计」节点启动本地 UI Agent。它先按小游戏玩法设计地图视角、玩法区域和 HUD，生成一张核心游戏页参考图；用户确认参考图后，才沿用同一视觉规则扩展开始页、游戏页和胜负页面，并生成素材清单、独立资源与交接表。
6. UI 通过后，工作台自动派发美术和动画任务。美术 Agent 补齐、修复并统一独立素材；动画 Agent 判断是否需要序列帧或 Cocos Tween，必要时输出帧文件与动画规格，不需要时明确标记无需动画。用户确认素材包后才进入开发。
   每个岗位开始前由主 Agent 保存任务派发单；岗位交付后先进入“主 Agent 验收中”，生成结构化验收报告。缺少必需产物时不会进入下一岗位。
7. 在「全部项目」打开任务，查看版本结果和验收证据。技术输入、提示词和日志默认收进「技术记录」。当前及历史试玩构建都可从对应轮次打开。
8. 最终试玩通过后，到「运营制作」打开对应项目目录。交接单列出通过构建和录屏等文件。
9. 「游戏配置」提供单文件离线编辑器，用统一 JSON 管理道具、奖励、激励广告位和关卡。它可以在造趣中使用，也可以把 `web/game-config-editor.html` 随游戏一起打包；当前只导入、校验和下载 JSON，不上传 COS。

如果桌面窗口无法启动，可运行 `Start-Studio.cmd --browser`，打开终端显示的本地地址。首选端口为 8765 和 8766；若其他程序占用了其中一个，启动器会寻找下一组可用端口。设置 `STUDIO_PORT` 可指定主端口。启动器会复用当前安装的后台，并仅在没有进行中的游戏制作或运营任务时替换旧后台。需要手动重启时，可以双击 `Restart-Studio.cmd`。

## 文件位置

项目根目录由你选择。每个项目建立固定的 `game-<id>` 目录。

| 文件或目录 | 内容 |
| --- | --- |
| `project.json` | 当前构建路径、PRD、UI 参考图和最终验收版本 |
| `01_product/prd/v0.1/PRD.md` | 提交时确认的需求正文 |
| `01_product/prd/v0.1/approval.json` | 用户批准的 PRD 版本、时间和内容摘要 |
| `02_ui/<version>/screens/` | 已确认的参考图，以及按该图扩展的开始、游戏和胜负页面 |
| `02_ui/<version>/asset-plan.md` | UI 素材拆解、分层、复用和制作方式清单 |
| `02_ui/<version>/assets/` | 从该版整页 UI 提取并验证的独立素材 |
| `02_ui/<version>/handoff.md` | 提取坐标、方法、锚点、复用、补绘和验证记录 |
| `03_assets/<ui-version>/production/` | 美术 Agent 的补绘、修复、统一素材及交付说明 |
| `04_motion/<ui-version>/` | 动画 Agent 的需求判断、帧文件和 Cocos 动画规格 |
| `05_audio/` | 预留给音效制作阶段 |
| `06_cocos/game/` | 唯一可直接打开的 Cocos 工程。后续返工原地修改，通过 Git commit 和 `game-<id>-build-NNN` 标签保留版本，不再复制完整工程 |
| `07_builds/build-001/web/game/` | Cocos Web 试玩产物 |
| `08_qa/build-001/01/` | 结构化验收报告、启动日志及录像、玩法回归报告和局内、胜利、失败截图 |
| `09_marketing/build-001/handoff.json` | 最终验收后创建的运营交接单 |
| `10_runs/development/build-001/` | 固定输入清单、角色与阶段记录、开发结果、失败诊断、实际提示词和工具日志 |
| `web/game-config-editor.html` | 可独立运行或由造趣 iframe 挂载的通用游戏配置编辑器 |

主 Agent 的派发与验收证据随阶段保存：UI 参考图使用 `reference-assignment.json` 和 `reference-main-review.json`，完整页面使用 `pages-assignment.json` 和 `main-review.json`；美术、动画分别使用对应的 `*-assignment.json`、`*-main-review.json`；开发和验收保存 `main-review-development.json` 与 `main-review-qa.json`。

## 验收覆盖

构建完成后，程序检查双视口加载、画布、首页跳转、资源请求错误和 JavaScript 异常。新开发轮次还会在独立浏览器会话中，以固定关卡和随机种子执行真实输入，分别验证局内核心操作、胜利和失败。`gameplay-regression.json` 随构建记录断言、实际状态和失败步骤，已通过的关键帧进入运营交接。回归失败会阻断审批，可重试的构建或浏览器检查错误会带日志自动修复一次。已进入待验收的旧构建可按原流程处理。

`qa/graybox-playtest.json` 和 `qa/standard-playtest.json` 是 Cocos 工程随源码维护的回放脚本。正式制作可以沿用灰盒的关卡、种子和操作意图，并按正式布局调整坐标。录屏覆盖自动启动检查。操作手感、完整难度曲线、动效和声音仍需人工试玩。

原型演示包含专业 Agent 配置、每日提案、多阶段产出物和两层验收设计。桌面 MVP 已接入本地 UI、美术和动画角色任务，以及 Codex 开发、Cocos 构建、自动启动检查、版本化返工和最终验收交接。音效 Agent、每日定时、完整实机验收与自动剪辑仍需接入。

开发构建不会再只读取 UI 阶段的少量裁切样本。已批准的 `03_assets/<version>/production` 会复制到 `production-input/art-assets`；开发必须提交 `assets/game/art/art-usage.json`，主 Agent 使用 `art-usage-validation.json` 核对正式素材哈希、实际使用位置和玩法物品的一一映射。任何 `item_*` 缺失、标记未使用或多个物品共用同一目标文件都会阻断构建。

项目目录、Codex、Cocos 与自动验收交接在替身工具下完成联调。Windows 桌面窗口和真实工具链需要在目标机器运行验证。
