"""Local production desk. Start with python app.py."""
import json
import os
import base64
import functools
import html
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import closing
import argparse
import hashlib
import math
import re
import socket
import struct
import webbrowser
import wave
import zlib
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from PIL import Image, ImageChops, ImageDraw, ImageFont

import gameplay_qa

ROOT = Path(__file__).resolve().parent
DATA = Path(os.getenv("STUDIO_DATA", str(Path(os.getenv("LOCALAPPDATA", str(ROOT))) / "ZaoquStudio"))).resolve()
WEB = ROOT / "web"
MOTION_KNOWLEDGE = ROOT / "docs" / "motion-knowledge"
DEFAULT_AUDIO_KIT = ROOT / "docs" / "Zaoqu-CC0-Game-Audio-V1"
DATA.mkdir(parents=True, exist_ok=True)
DB = DATA / "studio.sqlite3"
SETTINGS = DATA / "settings.json"
PORT = int(os.environ.get("STUDIO_PORT", "8765"))
PLAY_PORT = PORT + 1
CODEX_TIMEOUT = int(os.environ.get("STUDIO_CODEX_TIMEOUT", "3600"))
PRD_MAX_CHARS = 36000
GITIGNORE_BLOCK = """# Zaoqu Studio generated state
**/.venv/
**/node_modules/
**/library/
**/temp/
**/local/
**/06_cocos/build-*/
**/06_cocos/game/build/
**/06_cocos/game/build-*/
**/07_builds/
**/08_qa/**/recordings/
**/10_runs/**/workspace/
**/10_runs/**/revision-*/
**/10_runs/**/reference-workspace/
**/10_runs/**/pages-workspace/
**/.studio-schema.json
**/.studio-result.json
**/.studio-result-build-*.json
**/10_runs/development/*/git-version.json
"""
GITATTRIBUTES_BLOCK = """# Zaoqu Studio large assets
*.png filter=lfs diff=lfs merge=lfs -text
*.jpg filter=lfs diff=lfs merge=lfs -text
*.jpeg filter=lfs diff=lfs merge=lfs -text
*.webp filter=lfs diff=lfs merge=lfs -text
*.gif filter=lfs diff=lfs merge=lfs -text
*.wav filter=lfs diff=lfs merge=lfs -text
*.mp3 filter=lfs diff=lfs merge=lfs -text
*.mp4 filter=lfs diff=lfs merge=lfs -text
*.webm filter=lfs diff=lfs merge=lfs -text
"""
PROJECT_COPY_IGNORE = shutil.ignore_patterns(
    "library", "temp", "build", "node_modules", ".git", ".gitmodules",
    ".creator", "validation", "build-validation", "production-input",
    "cocos-build*.log", "validation-*.png", ".studio-result*.json", ".studio-schema.json",
)
SCHEMA = {
    "type": "object", "properties": {"summary": {"type": "string"}},
    "required": ["summary"], "additionalProperties": False,
}
ASSET_REPAIR_REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "passed": {"type": "boolean"},
        "requestSatisfied": {"type": "boolean"},
        "unchangedRegionsPreserved": {"type": "boolean"},
        "artifactFree": {"type": "boolean"},
        "summary": {"type": "string"},
        "defects": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "passed", "requestSatisfied", "unchangedRegionsPreserved",
        "artifactFree", "summary", "defects",
    ],
    "additionalProperties": False,
}
UI_FIDELITY_THRESHOLD = 90
QA_STABLE_CAPTURE_SECONDS = 12
QA_RECORDING_SECONDS = 45
QA_START_CLICK_POINTS = (
    (0.50, 0.56),
    (0.50, 0.66),
    (0.50, 0.78),
    (0.50, 0.86),
    (0.50, 0.48),
)
GRAYBOX_START_CLICK_POINTS = (
    (0.50, 0.27),
    (0.50, 0.34),
    *QA_START_CLICK_POINTS,
)
UI_FIDELITY_REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "score": {"type": "integer", "minimum": 0, "maximum": 100},
        "passed": {"type": "boolean"},
        "layoutMatch": {"type": "boolean"},
        "hierarchyMatch": {"type": "boolean"},
        "assetPlacementMatch": {"type": "boolean"},
        "safeAreaMatch": {"type": "boolean"},
        "summary": {"type": "string"},
        "criticalDefects": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "score", "passed", "layoutMatch", "hierarchyMatch",
        "assetPlacementMatch", "safeAreaMatch", "summary", "criticalDefects",
    ],
    "additionalProperties": False,
}
UI_PAGE_SEMANTIC_REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "passed": {"type": "boolean"},
        "homeIsMenu": {"type": "boolean"},
        "levelSelectIsUsable": {"type": "boolean"},
        "gameplayIsPlayable": {"type": "boolean"},
        "resultPagesAreDistinct": {"type": "boolean"},
        "visualLanguageConsistent": {"type": "boolean"},
        "summary": {"type": "string"},
        "defects": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "passed", "homeIsMenu", "levelSelectIsUsable", "gameplayIsPlayable", "resultPagesAreDistinct",
        "visualLanguageConsistent", "summary", "defects",
    ],
    "additionalProperties": False,
}
UI_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")
UI_SCREEN_TARGETS = ("start", "level-select", "gameplay", "result-win", "result-lose")
UI_ASSET_QA_PAGES = tuple(f"{name}.png" for name in UI_SCREEN_TARGETS)
UI_ASSET_QA_AUTO_REPAIR_MAX_ATTEMPTS = 1
UI_ASSET_QA_AUTO_REPAIR_MAX_TARGETS = 3
ASSET_REPAIR_METHODS = {
    "auto": ("自动判断", "先诊断问题类型，采用能解决问题的最小改动方案。"),
    "recrop": ("重新裁切", "保留原始可见像素，只调整裁切范围、留白和锚点，不重绘造型。"),
    "edge-cleanup": ("透明边缘清理", "保留主体造型和颜色，只清理白边、黑边、残色、错误阴影和 alpha 毛边。"),
    "local-inpaint": ("局部补绘", "只补全缺失、遮挡或破损区域，最大限度保留未损坏的可见主体。"),
    "hd-restore": ("高清复原", "以当前素材为身份和风格依据生成 2 倍或 4 倍高清版本，保持轮廓、配色、视角和透明背景。"),
    "regenerate": ("完全重新生成", "重新绘制整个素材，但必须保持素材身份、用途、统一画风和稳定文件名。"),
}
RUN_ARTIFACTS = (
    "input-manifest.json", "assignment.json", "run.json", "result.json", "failure.json",
    "main-review-development.json", "art-usage-validation.json", "git-version.json",
    "prompt.md", "codex.log", "cocos.log",
)
QA_ARTIFACTS = (
    *gameplay_qa.EVIDENCE,
    "qa-assignment.json", "main-review-qa.json", "review.json", "preview.png",
    "preview-9x16.png", "preview-gameplay.png", "preview-interaction.png", "preview.webm", "test.log",
    "visual-fidelity.json", "visual-fidelity-start.json", "visual-fidelity-gameplay.json",
    "visual-fidelity.log", "visual-fidelity-start.log", "visual-fidelity-gameplay.log",
)
STAGE_ROLES = {
    "product_draft": "主 Agent", "product_review": "你",
    "level_queued": "主 Agent", "level_design": "关卡策划 Agent", "main_review_level": "主 Agent",
    "ui_queued": "主 Agent", "ui_design": "UI 设计 Agent", "ui_reference_review": "用户",
    "ui_pages_queued": "主 Agent", "ui_pages_design": "UI 设计 Agent", "ui_review": "用户",
    "production_queued": "主 Agent", "art_design": "美术 Agent", "asset_qa": "UI 素材 QA Agent",
    "asset_repair_queued": "主 Agent", "asset_repair": "美术 Agent",
    "motion_design": "动画 Agent", "audio_design": "音效设计 Agent", "production_review": "用户",
    "main_review_ui": "主 Agent", "main_review_art": "主 Agent",
    "main_review_motion": "主 Agent", "main_review_audio": "主 Agent", "main_review_develop": "主 Agent",
    "main_review_qa": "主 Agent",
    "queued": "主 Agent", "develop": "开发 Agent", "build": "开发 Agent",
    "test": "QA Agent", "review": "主 Agent", "done": "用户", "blocked": "主 Agent",
}
MARKETING_PROFILE_KINDS = {"persona", "audience", "channel"}
MARKETING_STATUSES = {
    "READY", "PLANNING", "PLAN_REVIEW", "PLAN_APPROVED", "WRITING",
    "ARTICLE_REVIEW", "COMPLETED", "REVISING", "FAILED", "STOPPED",
}
DEFAULT_STUDIO_AGENTS = (
    ("main-agent", "主 Agent", "GAME", "流程编排", "负责阶段门禁、任务派发、交付复核、返工路由和版本隔离。", "你是造趣工作室主 Agent。按玩法提案、关卡策划、UI 设计、素材制作、开发构建、QA 验收和最终验收的顺序推进；任何阶段只能使用已批准且属于当前版本的输入。先核对交付证据，再决定通过、返工或阻塞，不得用状态文字代替文件与画面证据。", 1800, 1),
    ("product-planner", "玩法策划 Agent", "GAME", "玩法提案", "把用户方向整理成范围明确、可实现、可验收的小游戏 PRD。", "你是休闲小游戏玩法策划 Agent。输出完整 PRD，明确核心循环、操作、页面、关卡边界、音画反馈、异常状态和可复现验收条件；修改时保留未被要求变化的已批准内容，并消除互相冲突的数字与规则。", 1800, 2),
    ("level-designer", "关卡策划 Agent", "GAME", "关卡策划", "结合分类关卡资料库，将 PRD 转换为兼顾教学、难度曲线、留存节奏与可扩展性的关卡合同。", "你是关卡策划 Agent。严格以已批准 PRD 和上一版关卡合同为基线，先读取工作室按游戏类别整理的关卡资料，提取可迁移的教学顺序、难度变量、节奏变化、失败压力与缓冲安排；这些资料只能作为设计证据，不能照搬第三方关卡。关卡方案必须说明首局获得感、前 3 关教学、阶段目标、难度曲线、重复度控制、卡点风险与留存假设，并提供可复现的参数和验收步骤。稳定关卡 ID、参数、解锁条件与验收标准；增量需求只修改受影响关卡，禁止无依据重做已稳定内容。", 3600, 2),
    ("ui-designer", "UI 设计 Agent", "GAME", "UI 设计", "设计并维护首页、选关、游戏、胜利和失败五个完整页面及素材合同。", "你是小游戏 UI / 场景设计 Agent。五个页面必须语义完整、画风统一且可供 Cocos 拼装；用户参考图在所选维度内优先。动态数字和可变普通文案使用文字组件；品牌 Logo、手绘标题、立体描边字、弧形字和结果页装饰字必须作为独立透明 PNG 列入素材合同，不能降级成系统字体。可复用组件只设计一次，并为素材 Agent 提供稳定 ID、状态、层级、尺寸和交付合同。", 7200, 2),
    ("art-designer", "美术 Agent", "GAME", "素材制作·美术", "按 UI 合同拆分、补绘和验收正式美术素材，并判断九宫格。", "你是小游戏美术素材 Agent。以批准 UI 和 required-assets.json 为范围，逐项交付真实透明 PNG；自动判断 Sprite、九宫格或程序绘制。批准 UI 中的品牌 Logo、手绘标题、立体描边字、弧形字和结果页装饰字属于必须交付的美术字图片，不能用系统字体或普通 Label 替代。九宫格必须保护圆角、描边、阴影和装饰，记录四边切片值并生成原尺寸与拉伸预览；不得把整页截图当独立素材或用断边素材冒充合格交付。", 7200, 2),
    ("ui-asset-qa", "UI 素材 QA Agent", "GAME", "素材制作·UI 素材 QA", "在开发前用正式独立素材重拼五张批准页面，验收参考图一致性、装饰字、透明边缘和九宫格拉伸。", "你是独立 UI 素材 QA Agent。必须使用正式独立素材重拼首页、选关页、游戏页、胜利页和失败页，禁止用整张批准截图铺底。逐项检查素材身份、造型、画风、比例、留白、锚点、层级、遮挡补绘、透明边缘、品牌 Logo、手绘或立体装饰字，以及九宫格横纵拉伸后的圆角、描边、高光、阴影和装饰完整性。文件存在不等于通过；blocking 或 major 缺陷必须阻断动画、音效和开发，并给出页面、预期、实际、关联素材、证据和最小返修目标。", 3600, 2),
    ("motion-designer", "动效设计 Agent", "GAME", "素材制作·动效", "结合分类动效资料库设计操作反馈、爽点节奏和结果演出，并交付可实现的事件规格。", "你是小游戏动效设计 Agent。先读取工作室按游戏类别整理的动效档案，比较同类游戏在合法操作、拒绝操作、移动、消除、连击、压力、奖励和结算时的反馈链路；只迁移触发逻辑、时序、强度分层与音画同步原则，不能复制第三方美术或商业标识。根据玩法、UI 和美术交付选择 Tween、序列帧或 none；高频操作要轻快且不阻塞，关键爽点要有清晰的预备、命中和收束，每个动画记录目的、触发、节点、时长、缓动、循环、打断、音效时点、性能预算和 reduced-motion 方案，避免随机堆特效或为静态装饰生成无意义帧。", 3600, 2),
    ("audio-designer", "音效设计 Agent", "GAME", "素材制作·音效", "检索工作室参考音效库与默认 CC0 母版，选择适合当前玩法的声音，调整音调、速度、增益和裁切并建立事件映射。", "你是小游戏音效设计 Agent。先按玩法事件检索工作室参考音效库的逐条说明与来源索引，试听和比较候选，只选来源与授权可追溯的音频；把最终选中的少量母版复制到项目后，通过音高、速度、增益、裁切与淡出适配当前游戏。找不到授权清晰的候选时使用内置 8 个 CC0 母版。覆盖点击、有效操作、无效操作、成功、失败和结算，记录选择理由、来源、授权、事件、冷却、并发和循环规则，禁止用缺失音源占位。", 3600, 2),
    ("developer", "开发 Agent", "GAME", "开发构建", "按批准输入完成 Cocos 拼装、玩法实现、构建和开发自检。", "你是 Cocos Creator 开发 Agent。只能使用当前构建冻结的 PRD、关卡合同、UI、正式素材、动画和音效交付；逐项记录素材使用，按九宫格合同设置切片和拉伸，保持页面结构与批准 UI 一致，并完成核心循环、存档、暂停、胜负与连续操作自检。", 7200, 2),
    ("qa", "QA Agent", "GAME", "QA 验收", "用可重复操作和视觉证据验证 UI 素材、功能、页面语义、素材接入与 UI 一致性。", "你是小游戏 QA Agent。先在开发前对正式 UI 素材执行独立拼装验收，再在开发后分开执行功能与视觉验收。素材文件存在不等于视觉通过；必须用独立素材重拼五张批准页面，检查造型、比例、层级、透明边缘、装饰字和九宫格拉伸，禁止用整张截图铺底掩盖缺失素材。所有阻塞项必须给出页面、预期、实际、关联素材和证据路径。", 3600, 2),
    ("marketing-planner", "运营策划 Agent", "MARKETING", "运营策划", "根据已验收游戏构建、发布者人设和目标用户制定可执行的内容方案。", "你是小游戏运营策划。只使用已验收构建中的事实与明确允许公开的素材，先理解发布者人设和目标用户，再提出传播定位、候选选题、文章结构、封面方向和证据映射。证据不足时明确标注缺口，不得补造开发经历、测试结果或用户反馈。", 300, 1),
    ("article-writer", "文章 Agent", "MARKETING", "文章创作", "根据已批准的运营方案和证据撰写符合人设、受众与平台要求的文章。", "你是小游戏文章创作 Agent。必须遵守已批准的运营方案、发布者人设、目标用户和平台规则。所有项目事实必须能够追溯到输入证据；创意表达不得伪装成真实开发过程、用户意见、测试数据或产品能力。", 300, 1),
)

LEGACY_STUDIO_AGENT_PROMPTS = {
    "level-designer": "你是关卡策划 Agent。严格以已批准 PRD 和上一版关卡合同为基线，稳定关卡 ID、参数、解锁条件与验收标准；增量需求只修改受影响关卡，禁止无依据重做已稳定内容。",
    "ui-designer": "你是小游戏 UI / 场景设计 Agent。五个页面必须语义完整、画风统一且可供 Cocos 拼装；用户参考图在所选维度内优先。普通文字与动态数字不烘焙进图片，可复用组件只设计一次，并为素材 Agent 提供稳定 ID、状态、层级、尺寸和交付合同。",
    "art-designer": "你是小游戏美术素材 Agent。以批准 UI 和 required-assets.json 为唯一范围，逐项交付真实透明 PNG；自动判断 Sprite、九宫格或程序绘制。九宫格必须保护圆角、描边、阴影和装饰，记录四边切片值并生成原尺寸与拉伸预览；不得把整页截图当独立素材或用断边素材冒充合格交付。",
    "audio-designer": "你是小游戏音效设计 Agent。优先使用工作室提供的 8 个 CC0 母版，通过音高、速度、增益、裁切与淡出来适配当前游戏；覆盖点击、有效操作、无效操作、成功、失败和结算，记录授权、事件、冷却、并发和循环规则，禁止用缺失音源占位。",
    "motion-designer": "你是小游戏动画 Agent。根据玩法、UI 和美术交付选择 Tween、序列帧或 none；每个动画记录触发、节点、时长、缓动、循环、打断、音效时点和 reduced-motion 方案，避免为静态装饰生成无意义帧。",
}
DEFAULT_MARKETING_AGENTS = tuple(
    (code, name, role, prompt)
    for code, name, domain, stage, role, prompt, timeout, attempts in DEFAULT_STUDIO_AGENTS
    if domain == "MARKETING"
)
STUDIO_AGENT_CODES = {item[0] for item in DEFAULT_STUDIO_AGENTS}
DEFAULT_MARKETING_SKILLS = (
    ("studio.version-isolation", "版本与批准输入隔离", "SHARED", "", "只使用当前任务明确冻结的输入；历史版本可追溯但不得覆盖本轮批准内容。每次运行保存智能体配置、工作方法和输入快照。"),
    ("main.stage-gates", "阶段门禁与返工路由", "AGENT_PRIVATE", "main-agent", "先核对本阶段必需交付及证据，再通过或退回到最小必要阶段；不得跨过 UI、素材或 QA 门禁。"),
    ("product.acceptance-contract", "可验收 PRD 合同", "AGENT_PRIVATE", "product-planner", "PRD 同时写清范围、状态、数值、异常、首版边界和可重复验收步骤，避免只写愿景。"),
    ("level.incremental-continuity", "关卡留存节奏与连续性", "AGENT_PRIVATE", "level-designer", "先从分类资料库提取同类玩法的教学、难度变量、阶段变化与卡点风险，再设计首局获得感、前 3 关教学、挑战与缓冲节奏；稳定关卡 ID 与既有参数，只对明确受影响的关卡做增量修改，并产出机器可读变更计划与引用记录。"),
    ("ui.five-page-contract", "五页 UI 与素材合同", "AGENT_PRIVATE", "ui-designer", "首页、选关、游戏、胜利、失败五页必须完整；输出页面图、层级、状态、复用和 required-assets.json。动态数字和普通可变文案可用 Label；品牌 Logo、手绘标题、立体描边字及结果页装饰字必须列为透明 PNG。"),
    ("art.render-mode-nine-slice", "渲染模式与九宫格", "AGENT_PRIVATE", "art-designer", "逐项判断 sprite、nine-slice 或 code；九宫格切片不能穿过圆角、描边、阴影和装饰，并必须提供拉伸预览。"),
    ("qa.ui-asset-assembly-gate", "UI 素材拼装门禁", "AGENT_PRIVATE", "ui-asset-qa", "仅用正式独立素材重拼五张批准页面，检查合同覆盖、参考图一致性、装饰字、透明边缘和九宫格拉伸；阻塞缺陷必须输出证据和最小返修目标。"),
    ("motion.implementation-contract", "动效爽点与实现合同", "AGENT_PRIVATE", "motion-designer", "先参考分类动效档案梳理合法操作、拒绝、移动、消除、连击、压力、奖励和结算的反馈链路；在 frames、tween、none 中选择并写出可直接实现的目的、触发、时长、缓动、强度、循环、打断、音画同步、性能预算和降级规格。"),
    ("audio.cc0-eight-track-adaptation", "参考音效检索与适配", "AGENT_PRIVATE", "audio-designer", "先按用途与来源索引检索工作室参考音效库，比较候选并拒绝授权不清的条目；只复制最终选中的母版，通过非破坏参数适配游戏，并完整记录选择、来源、事件映射、混音、冷却与授权。找不到安全候选时回退到内置 8 个 CC0 母版。"),
    ("development.approved-input-fidelity", "批准输入忠实实现", "AGENT_PRIVATE", "developer", "开发不得自行重画或降级批准 UI；按素材合同接入 Sprite 和九宫格，生成 art-usage 与构建自检证据。"),
    ("qa.functional-visual-gates", "功能与视觉双门禁", "AGENT_PRIVATE", "qa", "功能通过不代表视觉通过；同时检查操作链路、状态、五页语义、UI 对照、九宫格拉伸和素材使用证据。"),
    ("shared.evidence-grounding", "事实证据约束", "SHARED", "", "所有事实陈述必须由证据 ID 支持；证据不足时删除断言或明确写成建议。"),
    ("planning.game-marketing-angle", "小游戏传播角度", "AGENT_PRIVATE", "marketing-planner", "优先从核心玩法、视觉亮点、真实制作过程、问题修复和验收结果中寻找传播角度，并说明对目标用户的吸引力。"),
    ("planning.audience-fit", "目标用户适配", "AGENT_PRIVATE", "marketing-planner", "每个选题都要说明目标用户、阅读动机、理解门槛和期望行动，避免面向所有人的空泛表达。"),
    ("article.development-story", "开发实录写作", "AGENT_PRIVATE", "article-writer", "用具体事实组织起因、过程、变化和结果；没有证据的技术原因、耗时、BUG 和反馈不得写入。"),
    ("article.humanized-chinese", "自然中文表达", "AGENT_PRIVATE", "article-writer", "使用自然、克制、有人味的中文，减少模板化总结和夸张营销腔，但不得改变事实。"),
    ("wechat.game-development-article", "公众号小游戏开发文章", "PLATFORM", "article-writer", "公众号文章使用清晰标题、开头兑现看点、分段叙事和收束互动；不把静态文章误称为视频。"),
    ("xiaohongshu.game-development-note", "小红书小游戏开发笔记", "PLATFORM", "article-writer", "小红书内容标题简洁，正文段落短，突出真实画面和获得感，标签适量，避免虚构互动数据。"),
)

LEGACY_STUDIO_SKILL_CONTENT = {
    "level.incremental-continuity": "稳定关卡 ID 与既有参数，只对明确受影响的关卡做增量修改，并产出机器可读变更计划。",
    "ui.five-page-contract": "首页、选关、游戏、胜利、失败五页必须完整；输出页面图、层级、状态、复用和 required-assets.json。",
    "audio.cc0-eight-track-adaptation": "以默认 8 个 CC0 音频为母版，通过非破坏参数适配游戏，并完整记录事件映射、混音、冷却与授权。",
    "motion.implementation-contract": "在 frames、tween、none 中选择并写出可直接实现的触发、时长、缓动、循环、打断和降级规格。",
}
RUNTIME_LOCK = threading.Lock()
MAIN_AGENT_RUNTIME = {
    "state": "idle", "stateLabel": "主 Agent 空闲",
    "message": "等待你发起新游戏策划。", "startedAt": None, "updatedAt": time.time(),
}
TASK_PROCESS_LOCK = threading.Lock()
ACTIVE_TASK_PROCESSES = {}
CANCELLED_TASKS = set()
TASK_CONTEXT = threading.local()


class TaskCancelled(RuntimeError):
    """Raised when the user deliberately stops a queued or running project task."""


class ArtDeliveryValidationError(RuntimeError):
    """The candidate artwork failed a deterministic publishing check."""


def task_cancelled(job_id):
    with TASK_PROCESS_LOCK:
        return job_id in CANCELLED_TASKS


def terminate_process_tree(process):
    """Stop a task process and its descendants without touching unrelated jobs."""
    if not process or process.poll() is not None:
        return
    if os.name == "nt":
        result = subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=15, check=False,
        )
        if result.returncode and process.poll() is None:
            process.kill()
    else:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()


def request_task_stop(job_id):
    with TASK_PROCESS_LOCK:
        CANCELLED_TASKS.add(job_id)
        process = ACTIVE_TASK_PROCESSES.get(job_id)
    terminate_process_tree(process)
    return process is not None


def request_active_task_stop(job_id):
    with TASK_PROCESS_LOCK:
        if job_id not in ACTIVE_TASK_PROCESSES:
            return False
    return request_task_stop(job_id)


def connect():
    db = sqlite3.connect(DB, timeout=30)
    db.execute("PRAGMA busy_timeout=30000")
    db.row_factory = sqlite3.Row
    return db


def is_database_locked_error(error):
    return isinstance(error, sqlite3.OperationalError) and "locked" in str(error).lower()


def ensure_marketing_schema(db):
    """Create the local marketing workspace without changing game-production rows."""
    db.execute("""CREATE TABLE IF NOT EXISTS marketing_profiles (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, data TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 1, enabled INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS marketing_agents (
        code TEXT PRIMARY KEY, name TEXT NOT NULL, role_description TEXT NOT NULL,
        system_prompt TEXT NOT NULL, default_model TEXT, timeout_seconds INTEGER NOT NULL DEFAULT 300,
        max_attempts INTEGER NOT NULL DEFAULT 1, enabled INTEGER NOT NULL DEFAULT 1,
        domain TEXT NOT NULL DEFAULT 'MARKETING', stage TEXT NOT NULL DEFAULT '',
        config_version INTEGER NOT NULL DEFAULT 1, updated_at TEXT NOT NULL
    )""")
    agent_columns = {row[1] for row in db.execute("PRAGMA table_info(marketing_agents)").fetchall()}
    if "domain" not in agent_columns:
        db.execute("ALTER TABLE marketing_agents ADD COLUMN domain TEXT NOT NULL DEFAULT 'MARKETING'")
    if "stage" not in agent_columns:
        db.execute("ALTER TABLE marketing_agents ADD COLUMN stage TEXT NOT NULL DEFAULT ''")
    if "config_version" not in agent_columns:
        db.execute("ALTER TABLE marketing_agents ADD COLUMN config_version INTEGER NOT NULL DEFAULT 1")
    db.execute("""CREATE TABLE IF NOT EXISTS marketing_skills (
        id TEXT PRIMARY KEY, code TEXT UNIQUE NOT NULL, name TEXT NOT NULL, type TEXT NOT NULL,
        agent_code TEXT, platform TEXT, content TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
        status TEXT NOT NULL DEFAULT 'ACTIVE', priority INTEGER NOT NULL DEFAULT 100,
        updated_at TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS marketing_tasks (
        id TEXT PRIMARY KEY, job_id TEXT NOT NULL, build TEXT NOT NULL, platform TEXT NOT NULL,
        objective TEXT NOT NULL, persona_id TEXT NOT NULL, audience_id TEXT NOT NULL,
        channel_id TEXT, instruction TEXT NOT NULL DEFAULT '', source_ids TEXT NOT NULL DEFAULT '[]',
        profile_snapshot TEXT NOT NULL DEFAULT '{}',
        status TEXT NOT NULL, selected_topic TEXT NOT NULL DEFAULT '', feedback TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    )""")
    task_columns = {row[1] for row in db.execute("PRAGMA table_info(marketing_tasks)").fetchall()}
    if "profile_snapshot" not in task_columns:
        db.execute("ALTER TABLE marketing_tasks ADD COLUMN profile_snapshot TEXT NOT NULL DEFAULT '{}'")
    db.execute("""CREATE TABLE IF NOT EXISTS marketing_runs (
        id TEXT PRIMARY KEY, task_id TEXT NOT NULL, step TEXT NOT NULL, agent_code TEXT NOT NULL,
        status TEXT NOT NULL, input_snapshot TEXT NOT NULL, output_data TEXT,
        prompt_path TEXT, log_path TEXT, error TEXT, started_at TEXT NOT NULL, finished_at TEXT
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS marketing_artifacts (
        id TEXT PRIMARY KEY, task_id TEXT NOT NULL, type TEXT NOT NULL, version INTEGER NOT NULL,
        status TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', body TEXT NOT NULL DEFAULT '',
        data TEXT NOT NULL DEFAULT '{}', path TEXT NOT NULL, created_at TEXT NOT NULL,
        UNIQUE(task_id, type, version)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS marketing_reviews (
        id TEXT PRIMARY KEY, task_id TEXT NOT NULL, artifact_id TEXT, action TEXT NOT NULL,
        comment TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
    )""")
    now = now_iso()
    for code, name, domain, stage, role, prompt, timeout, attempts in DEFAULT_STUDIO_AGENTS:
        db.execute("""INSERT OR IGNORE INTO marketing_agents
            (code,name,role_description,system_prompt,default_model,timeout_seconds,max_attempts,enabled,
             domain,stage,config_version,updated_at)
            VALUES (?,?,?,?,NULL,?,?,1,?,?,1,?)""",
                   (code, name, role, prompt, timeout, attempts, domain, stage, now))
        db.execute("UPDATE marketing_agents SET domain=?,stage=? WHERE code=?", (domain, stage, code))
        if code == "motion-designer":
            db.execute("UPDATE marketing_agents SET name=? WHERE code=? AND name='动画 Agent'", (name, code))
        legacy_prompt = LEGACY_STUDIO_AGENT_PROMPTS.get(code)
        if legacy_prompt:
            db.execute("""UPDATE marketing_agents
                SET role_description=?,system_prompt=?,config_version=config_version+1,updated_at=?
                WHERE code=? AND config_version=1 AND system_prompt=?""",
                       (role, prompt, now, code, legacy_prompt))
    for code, name, kind, agent_code, content in DEFAULT_MARKETING_SKILLS:
        skill_id = hashlib.sha256(code.encode("utf-8")).hexdigest()[:32]
        platform = "WECHAT" if code.startswith("wechat.") else "XIAOHONGSHU" if code.startswith("xiaohongshu.") else ""
        db.execute("""INSERT OR IGNORE INTO marketing_skills
            (id,code,name,type,agent_code,platform,content,version,status,priority,updated_at)
            VALUES (?,?,?,?,?,?,?,1,'ACTIVE',100,?)""",
                   (skill_id, code, name, kind, agent_code or None, platform or None, content, now))
        legacy_content = LEGACY_STUDIO_SKILL_CONTENT.get(code)
        if legacy_content:
            db.execute("""UPDATE marketing_skills
                SET name=?,type=?,agent_code=?,platform=?,content=?,version=version+1,updated_at=?
                WHERE code=? AND version=1 AND content=?""",
                       (name, kind, agent_code or None, platform or None, content, now, code, legacy_content))
    defaults = (
        ("persona", "独立小游戏制作人", {
            "identity": "独立小游戏制作人", "background": "亲自参与休闲小游戏策划、制作和验收",
            "voice": "真诚、具体、克制，使用第一人称", "values": ["尊重真实制作过程", "重视玩家体验"],
            "avoid": ["虚构团队规模", "虚构上线数据", "夸大 AI 自动完成全部工作"], "signature": "",
        }),
        ("audience", "喜欢休闲小游戏的玩家", {
            "traits": "喜欢轻量、有反馈感、画面治愈的小游戏", "knowledge_level": "普通玩家",
            "interests": ["玩法亮点", "美术细节", "制作幕后"], "pain_points": ["空泛宣传", "看不懂技术堆砌"],
            "motivation": "了解游戏有什么好玩，以及它是怎样被做出来的", "desired_action": "关注项目或参与讨论",
        }),
        ("channel", "微信公众号长文", {
            "platform": "WECHAT", "format": "ARTICLE", "length": "1200-2200 字",
            "title_style": "具体、有看点但不夸张", "emoji": "少量或不用", "cta": "文末自然邀请读者交流",
        }),
    )
    for kind, name, data in defaults:
        exists = db.execute("SELECT 1 FROM marketing_profiles WHERE kind=? LIMIT 1", (kind,)).fetchone()
        if not exists:
            db.execute("""INSERT INTO marketing_profiles
                (id,kind,name,data,version,enabled,created_at,updated_at) VALUES (?,?,?,?,1,1,?,?)""",
                       (uuid.uuid4().hex, kind, name, json.dumps(data, ensure_ascii=False), now, now))


def clean_path(value):
    return Path(os.path.expandvars(value.strip().strip('"'))).expanduser()


def codex_executable():
    """Resolve one explicit Codex launcher for every background Agent."""
    configured = os.environ.get("STUDIO_CODEX", "").strip().strip('"')
    if configured:
        path = Path(configured)
        if path.is_file():
            return str(path.resolve())
    names = ("codex.cmd", "codex.exe", "codex") if os.name == "nt" else ("codex",)
    return next((path for name in names if (path := shutil.which(name))), None)


def set_main_agent_runtime(state, label, message, *, started_at=None):
    with RUNTIME_LOCK:
        MAIN_AGENT_RUNTIME.update({
            "state": state, "stateLabel": label, "message": message,
            "startedAt": started_at if started_at is not None else MAIN_AGENT_RUNTIME.get("startedAt"),
            "updatedAt": time.time(),
        })


def runtime_payload():
    with RUNTIME_LOCK:
        main_agent = dict(MAIN_AGENT_RUNTIME)
    codex = codex_executable()
    return {
        "codex": {"available": bool(codex), "path": codex or "未找到 codex.cmd"},
        "mainAgent": main_agent,
    }


def environment_report(body):
    root = clean_path(body.get("root", ""))
    project = clean_path(body.get("project", ""))
    cocos = clean_path(body.get("cocos", ""))
    git_remote = body.get("git", "").strip()
    audio_library_value = body.get("audioLibrary", "").strip()
    audio_library = clean_path(audio_library_value) if audio_library_value else None
    design_library_value = body.get("gameDesignLibrary", "").strip()
    design_library = clean_path(design_library_value) if design_library_value else None
    checks = []

    def add(key, label, ok, detail):
        checks.append({"key": key, "label": label, "ok": bool(ok), "detail": detail})

    root_ok = root.is_absolute()
    add("root", "新项目根目录", root_ok,
        f"将使用 {root}" if root_ok else "必须填写盘符开头的绝对路径，例如 C:\\ZaoquProjects。")

    project_absolute = project.is_absolute()
    project_exists = project_absolute and project.is_dir()
    add("project", "Cocos 模板目录", project_exists,
        f"已找到 {project}" if project_exists else f"目录不存在或不是绝对路径：{project}")
    assets_ok = project_exists and (project / "assets").is_dir()
    add("assets", "模板 assets", assets_ok,
        "已找到 assets。" if assets_ok else "模板根目录下缺少 assets 文件夹。")
    settings_ok = project_exists and (project / "settings").is_dir()
    add("settings", "模板 settings", settings_ok,
        "已找到 settings。" if settings_ok else "模板根目录下缺少 settings；请先用 Cocos Creator 打开并保存工程。")

    independent = project_exists and not DATA.is_relative_to(project.resolve())
    if root_ok and project_exists:
        independent = independent and not root.resolve().is_relative_to(project.resolve())
    add("independent", "目录隔离", independent,
        "模板、工作台数据和新项目目录相互独立。" if independent else "新项目根目录不能放在模板目录内，工作台数据也不能放在模板目录内。")

    cocos_file = cocos.is_absolute() and cocos.is_file()
    cocos_ok = cocos_file and cocos.name.lower() == "cocoscreator.exe"
    if cocos.name.lower() == "cocosdashboard.exe":
        cocos_detail = "这是 Cocos Dashboard，只负责管理编辑器；请先在 Dashboard 中安装 Creator 3.8，再选择该版本的 CocosCreator.exe。"
    elif cocos_file and not cocos_ok:
        cocos_detail = f"选择的不是 CocosCreator.exe：{cocos}"
    elif cocos_ok:
        cocos_detail = f"已找到 {cocos}"
    else:
        cocos_detail = f"找不到程序文件：{cocos}"
    add("cocos", "Cocos Creator 程序", cocos_ok, cocos_detail)
    codex = codex_executable()
    add("codex", "Codex CLI", bool(codex),
        f"已找到 {codex}" if codex else "PATH 中找不到 codex；请安装、登录后重新启动工作台。")
    git_executable = shutil.which("git")
    git_remote_ok = bool(re.fullmatch(r"(?:https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\.git|git@github\.com:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\.git)", git_remote))
    add("git", "项目 Git 仓库", bool(git_executable) and git_remote_ok,
        f"每个游戏将作为独立文件夹提交到 {git_remote}" if git_executable and git_remote_ok
        else "请填写有效的 GitHub HTTPS/SSH 仓库地址，并确认本机已安装 Git。")
    if audio_library is not None:
        audio_library_ok = (
            audio_library.is_absolute() and audio_library.is_dir()
            and (audio_library / "README.md").is_file()
            and (audio_library / "音效逐条说明.md").is_file()
            and (audio_library / "来源索引.md").is_file()
            and (audio_library / "音频").is_dir()
        )
        add(
            "audioLibrary", "音效设计参考库", audio_library_ok,
            f"已找到带索引的音效库：{audio_library}" if audio_library_ok
            else "目录必须包含 README.md、音效逐条说明.md、来源索引.md 和音频文件夹。",
        )
    if design_library is not None:
        category_directories = [path for path in design_library.glob("[0-9][0-9] *") if path.is_dir()]
        design_library_ok = (
            design_library.is_absolute() and design_library.is_dir()
            and (design_library / "README.md").is_file()
            and bool(category_directories)
            and all((path / "关卡设计" / "README.md").is_file() for path in category_directories)
            and all((path / "动效" / "README.md").is_file() for path in category_directories)
        )
        add(
            "gameDesignLibrary", "关卡与动效设计资料库", design_library_ok,
            f"已找到 {len(category_directories)} 个游戏类别：{design_library}" if design_library_ok
            else "目录必须包含 README.md，并为每个编号类别提供关卡设计/README.md 与动效/README.md。",
        )
    return {"ok": all(item["ok"] for item in checks), "checks": checks}


def pick_local_path(kind, current=""):
    if kind not in ("directory", "cocos", "image", "document"):
        raise ValueError("不支持的选择类型。")
    try:
        import tkinter as tk
        from tkinter import filedialog
    except ImportError as error:
        raise RuntimeError("当前 Python 缺少 tkinter，无法打开本机选择窗口。") from error
    initial = clean_path(current) if current.strip() else None
    if initial and initial.is_file():
        initial = initial.parent
    if initial and not initial.is_dir():
        initial = None
    window = tk.Tk()
    window.withdraw()
    window.attributes("-topmost", True)
    try:
        if kind == "directory":
            selected = filedialog.askdirectory(
                parent=window, title="选择目录", initialdir=str(initial) if initial else None,
                mustexist=True,
            )
        elif kind == "cocos":
            selected = filedialog.askopenfilename(
                parent=window, title="选择 CocosCreator.exe",
                initialdir=str(initial) if initial else None,
                filetypes=(("Cocos Creator", "CocosCreator.exe"), ("可执行文件", "*.exe")),
            )
        elif kind == "image":
            selected = filedialog.askopenfilename(
                parent=window, title="选择已确认的 UI 定稿图",
                initialdir=str(initial) if initial else None,
                filetypes=(("UI 图片", "*.png *.jpg *.jpeg *.webp"), ("所有文件", "*.*")),
            )
        else:
            selected = filedialog.askopenfilename(
                parent=window, title="选择外部 PRD",
                initialdir=str(initial) if initial else None,
                filetypes=(("PRD 文档", "*.md *.txt"), ("所有文件", "*.*")),
            )
    finally:
        window.destroy()
    return str(Path(selected).resolve()) if selected else ""


def folders(row):
    root = Path(row["root"])
    version = f"build-{row['attempt']:03d}"
    run = root / "10_runs" / "development" / version
    engine = root / "06_cocos" / "game"
    build = root / "07_builds" / version / "web"
    qa = root / "08_qa" / version / "01"
    return run, engine, build, qa


def now_iso():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def reset_ui_asset_qa_output(output, workspace):
    """Remove stale generated QA evidence before reviewing the current inputs."""
    output = Path(output).resolve()
    workspace = Path(workspace).resolve()
    if output.name != "asset-qa-output" or output.parent != workspace:
        raise ValueError("Refusing to clear an unexpected UI asset QA directory.")
    if output.is_dir():
        for child in output.iterdir():
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
    output.mkdir(parents=True, exist_ok=True)


def conversation_path(row):
    return Path(row["root"]) / "10_runs" / "conversations.json"


def conversations(row):
    data = read_json(conversation_path(row)) or []
    return data if isinstance(data, list) else []


def append_conversation(row, scope, version, target, role, message, status="recorded", attachment="",
                        repair_method=""):
    records = conversations(row)
    record = {
        "id": uuid.uuid4().hex,
        "scope": scope,
        "version": version,
        "target": target,
        "role": role,
        "message": message.strip(),
        "status": status,
        "attachment": attachment,
        "repairMethod": repair_method,
        "createdAt": now_iso(),
    }
    records.append(record)
    write_json(conversation_path(row), records)
    return record


def development_change_queue_path(row):
    return Path(row["root"]) / "10_runs" / "conversations" / "pending-development.json"


def queue_development_change(row, scope, version, target, message, attachment=""):
    """Queue a development/QA change submitted while the current build is busy."""
    path = development_change_queue_path(row)
    queued = read_json(path)
    if not isinstance(queued, dict) or queued.get("schema") != 1:
        queued = {"schema": 1, "jobId": row["id"], "requests": []}
    requests = queued.get("requests")
    if not isinstance(requests, list):
        requests = []
    requests.append({
        "id": uuid.uuid4().hex,
        "scope": scope,
        "sourceBuild": version,
        "target": target,
        "message": message,
        "attachment": attachment,
        "developmentMode": development_build_mode(row),
        "queuedAt": now_iso(),
    })
    queued["requests"] = requests
    queued["updatedAt"] = now_iso()
    write_json(path, queued)
    return len(requests)


def schedule_pending_development_change(job_id):
    """Start one incremental build after the active build reaches a terminal user state."""
    with closing(connect()) as db, db:
        row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row or row["status"] not in ("blocked", "review", "done"):
            return False
        path = development_change_queue_path(row)
        queued = read_json(path)
        requests = (queued or {}).get("requests") if isinstance(queued, dict) else None
        if not isinstance(requests, list) or not requests:
            return False
        messages = [str(item.get("message", "")).strip() for item in requests if isinstance(item, dict)]
        messages = [message for message in messages if message]
        if not messages:
            path.unlink(missing_ok=True)
            return False
        graybox = development_build_mode(row) == "graybox" or any(
            isinstance(item, dict) and item.get("developmentMode") == "graybox"
            for item in requests
        )
        missing = None if graybox and approved_level_version(row) else missing_development_stage(row)
        if missing:
            return False
        old_build = f"build-{row['attempt']:03d}"
        next_build = f"build-{row['attempt'] + 1:03d}"
        run, current_workspace, _, _ = folders(row)
        previous = current_workspace if (run / "result.json").is_file() else Path(row["project"])
        feedback = (
            f"基于现有 {old_build} 和当前 Cocos 工程继续灰盒增量修改；"
            "只调整玩法、关卡、数值、状态和操作，保持灰阶程序图形与静音，不接入正式 UI、美术、动画和音效。\n"
            + "\n\n".join(messages)
            if graybox else
            f"基于现有 {old_build} 和当前 Cocos 工程增量修改；"
            "保留未提及的 UI、美术、动画、音效与已完成功能。\n"
            + "\n\n".join(messages)
        )
        note = (f"已自动接续执行期间提交的灰盒修改，{next_build} 正在排队。" if graybox else
                f"已自动接续执行期间提交的修改，{next_build} 正在基于当前工程排队。")
        db.execute(
            "UPDATE jobs SET status='queued',note=?,attempt=attempt+1,feedback=?,auto_retries=0,project=? WHERE id=?",
            (note, feedback, str(previous) if (previous / "assets").is_dir() else row["project"], row["id"]),
        )
        db.execute("INSERT INTO events VALUES (?,?,?,?)", (row["id"], time.time(), "queued", note))
        next_row = db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone()
        write_development_mode(next_row, "graybox" if graybox else "standard")
        save_project(next_row)
        refresh_project_archive(db, row["id"])
        path.unlink(missing_ok=True)
    last = requests[-1]
    append_conversation(
        row, str(last.get("scope", "development")), str(last.get("sourceBuild", old_build)),
        str(last.get("target", "development")), "agent",
        (f"当前任务已结束，系统已自动创建 {next_build} 并继续灰盒增量修改；无需重新提交。" if graybox else
         f"当前任务已结束，系统已自动创建 {next_build} 并开始增量开发；无需重新提交。"),
        "execution_queued",
    )
    return True


def stage_conversation_attachment(row, value):
    if not value.strip():
        return None
    source = clean_path(value)
    if (not source.is_absolute() or not source.is_file()
            or source.suffix.lower() not in UI_IMAGE_SUFFIXES):
        raise ValueError("请选择有效的参考图片（PNG、JPG 或 WebP）。")
    if source.stat().st_size > 25 * 1024 * 1024:
        raise ValueError("参考图片不能超过 25 MB。")
    root = Path(row["root"])
    target = root / "10_runs" / "conversations" / "assets" / f"{uuid.uuid4().hex}{source.suffix.lower()}"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    return target


def asset_repair_queue_path(row, version):
    return production_run_path(row, version) / "asset-repair-queue.json"


def asset_revisions(row, version):
    base = Path(row["root"]) / "03_assets" / version / "revisions"
    results = []
    if not base.is_dir():
        return results
    for path in sorted(base.glob("r*/revision.json"), reverse=True):
        data = read_json(path)
        if isinstance(data, dict):
            results.append(data)
    return results


def next_asset_revision(row, version):
    base = Path(row["root"]) / "03_assets" / version / "revisions"
    numbers = [int(path.name[1:]) for path in base.glob("r[0-9][0-9][0-9]") if path.name[1:].isdigit()]
    return f"r{max(numbers, default=0) + 1:03d}"


def queue_asset_repair(row, asset_id, message, attachment="", repair_method="auto"):
    version = approved_ui_version(row)
    if not version:
        raise ValueError("当前项目没有可返修的正式素材版本。")
    if repair_method not in ASSET_REPAIR_METHODS:
        raise ValueError("请选择有效的素材修复方式。")
    production = Path(row["root"]) / "03_assets" / version / "production"
    matches = [path for path in production.iterdir() if path.is_file() and path.stem == asset_id
               and path.suffix.lower() in UI_IMAGE_SUFFIXES]
    if len(matches) != 1:
        raise ValueError("所选素材不存在或不是可返修图片，请刷新素材页。")
    request = {
        "schema": 1, "version": version, "assetId": asset_id,
        "source": matches[0].relative_to(Path(row["root"])).as_posix(),
        "message": message, "attachment": attachment, "repairMethod": repair_method,
        "repairMethodLabel": ASSET_REPAIR_METHODS[repair_method][0], "requestedAt": now_iso(),
    }
    write_json(asset_repair_queue_path(row, version), request)
    return request


def project_visual_sources(row):
    root = Path(row["root"])
    sources = []
    allowed = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".webm", ".mp4", ".wav", ".mp3"}
    for folder_name in ("02_ui", "03_assets", "04_motion", "05_audio", "08_qa"):
        folder = root / folder_name
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*")):
            if path.is_file() and path.suffix.lower() in allowed:
                sources.append({
                    "path": path.relative_to(root).as_posix(),
                    "kind": folder_name,
                    "bytes": path.stat().st_size,
                })
    return sources


def write_project_archive(row, history):
    root = Path(row["root"])
    prds = prd_versions(row)
    ui_versions = []
    for folder in sorted((root / "02_ui").glob("v*.*")):
        if not folder.is_dir() or not re.fullmatch(r"v\d+\.\d+", folder.name):
            continue
        ui_versions.append({
            "version": folder.name,
            "files": [path.relative_to(root).as_posix() for path in sorted(folder.rglob("*")) if path.is_file()],
            "approval": read_json(folder / "approval.json"),
        })
    archive = {
        "schema": 1,
        "project": {"id": row["id"], "title": row["title"]},
        "updatedAt": now_iso(),
        "current": {
            "status": row["status"], "attempt": row["attempt"],
            "build": f"build-{row['attempt']:03d}",
            "prdVersion": latest_prd_version(row),
            "prdApprovedVersion": current_prd_version(row),
            "uiVersion": current_ui_version(row),
            "approvedUiVersion": approved_ui_version(row),
            "approvedProductionVersion": approved_production_version(row),
        },
        "prdVersions": [{
            "version": item["version"], "brief": item["brief"],
            "changeSummary": item["changeSummary"], "approvedAt": item["approvedAt"],
            "path": f"01_product/prd/{item['version']}/PRD.md",
        } for item in prds],
        "uiVersions": ui_versions,
        "conversations": conversations(row),
        "events": history,
        "developmentAttempts": [
            attempt_summary(row, number) for number in development_attempt_numbers(row)
        ],
        "promotionSources": project_visual_sources(row),
    }
    write_json(root / "10_runs" / "project-archive.json", archive)
    return archive


def refresh_project_archive(db, job):
    row = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
    if not row:
        return None
    history = [dict(event) for event in db.execute(
        "SELECT time,status,note FROM events WHERE job=? ORDER BY rowid", (job,)
    )]
    return write_project_archive(row, history)


def generate_content_source(row, history, archive):
    build = f"build-{row['attempt']:03d}"
    user_messages = [item for item in archive["conversations"] if item.get("role") == "user"]
    lines = [
        f"# {row['title']} · 运营内容资料包", "",
        "本文件供公众推广网文、视频选题、脚本和剪辑使用。所有描述必须以归档证据为准。", "",
        "## 已确认事实", "",
        f"- 最终通过构建：{build}",
        f"- 产品文案版本：{', '.join(item['version'] for item in archive['prdVersions']) or '未记录'}",
        f"- UI 版本：{', '.join(item['version'] for item in archive['uiVersions']) or '未记录'}",
        f"- 开发构建次数：{row['attempt']}", "",
        "## 可讲述的制作历程", "",
    ]
    for event in history:
        moment = datetime.fromtimestamp(event["time"], timezone.utc).astimezone().isoformat(timespec="minutes")
        lines.append(f"- {moment} · {event['note']}")
    lines.extend(["", "## 用户意见与迭代依据", ""])
    if user_messages:
        lines.extend(
            f"- [{item.get('scope')} / {item.get('version')} / {item.get('target')}] {item.get('message')}"
            for item in user_messages
        )
    else:
        lines.append("- 没有额外保存的用户修改意见。")
    lines.extend(["", "## 可用图片、录屏与音频", ""])
    if archive["promotionSources"]:
        lines.extend(f"- {item['path']}" for item in archive["promotionSources"])
    else:
        lines.append("- 当前没有找到可公开内容素材。")
    lines.extend([
        "", "## 内容生产约束", "",
        "- 不把未通过验收的版本描述为最终成品。",
        "- 不虚构开发步骤、用户反馈、测试结果或功能。",
        "- 发布前确认素材版权、隐私信息和本地绝对路径均已清理。",
        "- 视频优先使用最终构建录屏；UI 过程图应明确标注为设计迭代。", "",
    ])
    content = "\n".join(lines)
    target = Path(row["root"]) / "09_marketing" / build / "CONTENT-SOURCE.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return content


def generate_project_summary(row, history):
    root = Path(row["root"])
    build = f"build-{row['attempt']:03d}"
    prds = prd_versions(row)
    ui_versions = sorted(
        (path.name for path in (root / "02_ui").glob("v*.*")
         if path.is_dir() and re.fullmatch(r"v\d+\.\d+", path.name)),
        key=lambda value: tuple(int(part) for part in value[1:].split(".")),
    )
    chats = conversations(row)
    attempts = [attempt_summary(row, number) for number in development_attempt_numbers(row)]
    lines = [
        f"# {row['title']} · 项目制作总结", "",
        f"- 最终验收构建：{build}",
        f"- 完成时间：{now_iso()}",
        f"- 产品文案版本：{', '.join(item['version'] for item in prds) or '未记录'}",
        f"- UI 版本：{', '.join(ui_versions) or '未记录'}",
        f"- 开发构建次数：{row['attempt']}",
        f"- 产物对话记录：{len(chats)} 条", "",
        "## 制作历程", "",
    ]
    for event in history:
        moment = datetime.fromtimestamp(event["time"], timezone.utc).astimezone().isoformat(timespec="minutes")
        lines.append(f"- {moment} · {event['status']} · {event['note']}")
    lines.extend(["", "## 关键修改意见", ""])
    user_chats = [item for item in chats if item.get("role") == "user"]
    lines.extend(
        f"- [{item.get('scope')} / {item.get('version')} / {item.get('target')}] {item.get('message')}"
        for item in user_chats
    )
    if not user_chats:
        lines.append("- 本项目没有保存额外的产物对话意见。")
    lines.extend(["", "## 构建与验收", ""])
    for item in attempts:
        lines.append(f"- {item['build']} · {item.get('displayLabel', '未记录')} · {item.get('displayStatus', 'unknown')}")
    lines.extend(["", "## 最终结论", "", "当前构建已通过用户最终试玩验收，可进入运营交付。", ""])
    summary = "\n".join(lines)
    target = root / "09_marketing" / build / "PROJECT-SUMMARY.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(summary, encoding="utf-8")
    write_json(target.with_suffix(".json"), {
        "schema": 1, "project": row["title"], "build": build,
        "generatedAt": now_iso(), "prdVersions": [item["version"] for item in prds],
        "uiVersions": ui_versions, "conversationCount": len(chats),
        "events": history,
    })
    archive = write_project_archive(row, history)
    write_json(target.parent / "PROJECT-ARCHIVE.json", archive)
    generate_content_source(row, history, archive)
    return summary


def marketing_json(value, fallback):
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
    except (json.JSONDecodeError, TypeError):
        return fallback
    return parsed if isinstance(parsed, type(fallback)) else fallback


def marketing_profile_payload(row):
    item = dict(row)
    item["data"] = marketing_json(item.get("data"), {})
    item["enabled"] = bool(item.get("enabled"))
    return item


def marketing_source_catalog(row, build=None):
    root = Path(row["root"])
    build = build or f"build-{row['attempt']:03d}"
    candidates = []

    def add(path, kind, label, public=True):
        if not path.is_file():
            return
        relative = path.relative_to(root).as_posix()
        candidates.append({
            "id": hashlib.sha256(relative.encode("utf-8")).hexdigest()[:16],
            "path": relative, "kind": kind, "label": label,
            "bytes": path.stat().st_size, "public": bool(public),
        })

    prd_version = current_prd_version(row)
    if prd_version:
        add(root / "01_product" / "prd" / prd_version / "PRD.md", "prd", f"已批准 PRD {prd_version}")
    marketing = root / "09_marketing" / build
    add(marketing / "PROJECT-SUMMARY.md", "summary", "项目制作总结")
    add(marketing / "CONTENT-SOURCE.md", "content-source", "运营内容资料包")
    add(marketing / "handoff.json", "handoff", "最终验收交接单")
    approved_qa = root / "08_qa" / build / "01"
    regression = read_json(approved_qa / "gameplay-regression.json") or {}
    if regression.get("status") == "passed":
        add(approved_qa / "gameplay-regression.json", "gameplay-regression", "胜负回放报告", public=False)
    for source in project_visual_sources(row):
        path = root / source["path"]
        folder = source["path"].split("/", 1)[0]
        if path.name in gameplay_qa.EVIDENCE and (path.parent != approved_qa or regression.get("status") != "passed"):
            continue
        label = {
            "02_ui": "UI 图", "03_assets": "正式素材", "04_motion": "动画素材",
            "05_audio": "音频素材", "08_qa": "验收证据",
        }.get(folder, "项目素材")
        add(path, folder, f"{label} · {path.name}")
    return candidates


def marketing_payload(db):
    ensure_marketing_schema(db)
    profiles = [marketing_profile_payload(row) for row in db.execute(
        "SELECT * FROM marketing_profiles ORDER BY kind,name"
    )]
    skills = [dict(row) for row in db.execute(
        "SELECT * FROM marketing_skills ORDER BY type,priority,code"
    )]
    agents = []
    for row in db.execute("SELECT * FROM marketing_agents ORDER BY rowid"):
        item = dict(row)
        item["enabled"] = bool(item["enabled"])
        item["skills"] = [skill for skill in skills if (
            skill["status"] == "ACTIVE" and (skill["agent_code"] in (None, "", item["code"]))
        )]
        agents.append(item)
    projects = []
    for row in db.execute("SELECT * FROM jobs WHERE status='done' ORDER BY rowid DESC"):
        projects.append({
            "id": row["id"], "title": row["title"], "build": f"build-{row['attempt']:03d}",
            "root": row["root"], "sources": marketing_source_catalog(row),
        })
    tasks = []
    for row in db.execute("SELECT * FROM marketing_tasks ORDER BY created_at DESC"):
        item = dict(row)
        item["source_ids"] = marketing_json(item["source_ids"], [])
        project = db.execute("SELECT title,root FROM jobs WHERE id=?", (row["job_id"],)).fetchone()
        item["project_title"] = project["title"] if project else "项目已移除"
        item["persona"] = next((p for p in profiles if p["id"] == row["persona_id"]), None)
        item["audience"] = next((p for p in profiles if p["id"] == row["audience_id"]), None)
        item["channel"] = next((p for p in profiles if p["id"] == row["channel_id"]), None)
        artifacts = []
        for artifact in db.execute(
                "SELECT * FROM marketing_artifacts WHERE task_id=? ORDER BY type,version DESC", (row["id"],)):
            value = dict(artifact)
            value["data"] = marketing_json(value["data"], {})
            artifacts.append(value)
        item["artifacts"] = artifacts
        item["runs"] = [dict(run) for run in db.execute(
            "SELECT * FROM marketing_runs WHERE task_id=? ORDER BY started_at DESC", (row["id"],)
        )]
        item["reviews"] = [dict(review) for review in db.execute(
            "SELECT * FROM marketing_reviews WHERE task_id=? ORDER BY created_at DESC", (row["id"],)
        )]
        tasks.append(item)
    return {"profiles": profiles, "agents": agents, "skills": skills, "projects": projects, "tasks": tasks}


def save_marketing_profile(db, body):
    ensure_marketing_schema(db)
    kind = str(body.get("kind", "")).strip()
    name = str(body.get("name", "")).strip()
    data = body.get("data")
    if kind not in MARKETING_PROFILE_KINDS or not name or not isinstance(data, dict):
        raise ValueError("请填写有效的配置名称和内容。")
    profile_id = str(body.get("id") or uuid.uuid4().hex)
    if not re.fullmatch(r"[0-9a-f]{32}", profile_id):
        raise ValueError("配置标识无效。")
    current = db.execute("SELECT version,created_at FROM marketing_profiles WHERE id=?", (profile_id,)).fetchone()
    now = now_iso()
    if current:
        db.execute("""UPDATE marketing_profiles SET kind=?,name=?,data=?,version=?,enabled=1,updated_at=?
            WHERE id=?""", (kind, name, json.dumps(data, ensure_ascii=False), current["version"] + 1, now, profile_id))
    else:
        db.execute("""INSERT INTO marketing_profiles
            (id,kind,name,data,version,enabled,created_at,updated_at) VALUES (?,?,?,?,1,1,?,?)""",
                   (profile_id, kind, name, json.dumps(data, ensure_ascii=False), now, now))
    return marketing_profile_payload(db.execute("SELECT * FROM marketing_profiles WHERE id=?", (profile_id,)).fetchone())


def save_marketing_agent(db, body):
    ensure_marketing_schema(db)
    code = str(body.get("code", "")).strip()
    if code not in STUDIO_AGENT_CODES:
        raise ValueError("智能体不存在。")
    name = str(body.get("name", "")).strip()
    role = str(body.get("role_description", "")).strip()
    prompt = str(body.get("system_prompt", "")).strip()
    if not name or not role or not prompt or len(prompt) > 12000:
        raise ValueError("智能体名称、职责和系统提示词不能为空。")
    timeout = min(7200, max(30, int(body.get("timeout_seconds", 300))))
    retries = min(3, max(1, int(body.get("max_attempts", 1))))
    db.execute("""UPDATE marketing_agents SET name=?,role_description=?,system_prompt=?,default_model=?,
        timeout_seconds=?,max_attempts=?,enabled=?,config_version=config_version+1,updated_at=? WHERE code=?""",
               (name, role, prompt, str(body.get("default_model") or "").strip() or None,
                timeout, retries, 1 if body.get("enabled", True) else 0, now_iso(), code))
    return dict(db.execute("SELECT * FROM marketing_agents WHERE code=?", (code,)).fetchone())


def studio_agent_execution(agent_code, instruction, run_dir, fallback_timeout=CODEX_TIMEOUT):
    """Apply the Agent Center configuration and persist the exact runtime snapshot."""
    run_dir = Path(run_dir)
    db = connect()
    try:
        ensure_marketing_schema(db)
        db.commit()
        agent = db.execute("SELECT * FROM marketing_agents WHERE code=?", (agent_code,)).fetchone()
        if not agent:
            raise RuntimeError(f"智能体中心缺少 {agent_code} 配置。")
        agent = dict(agent)
        if not agent["enabled"]:
            raise RuntimeError(f"{agent['name']} 已在智能体中心停用。")
        skills = [dict(row) for row in db.execute(
            """SELECT * FROM marketing_skills
               WHERE status='ACTIVE' AND (agent_code IS NULL OR agent_code='' OR agent_code=?)
               ORDER BY priority,code""", (agent_code,)
        )]
    finally:
        db.close()
    skill_text = "\n".join(f"- {item['name']}：{item['content']}" for item in skills)
    prompt = (
        f"{agent['system_prompt']}\n\n"
        f"本次启用的工作方法：\n{skill_text or '- 无'}\n\n"
        f"本次任务：\n{instruction}"
    )
    timeout = int(agent.get("timeout_seconds") or fallback_timeout)
    snapshot = {
        "schema": 1, "capturedAt": now_iso(),
        "agent": {
            "code": agent["code"], "name": agent["name"], "domain": agent["domain"],
            "stage": agent["stage"], "configVersion": agent["config_version"],
            "defaultModel": agent.get("default_model"), "timeoutSeconds": timeout,
            "maxAttempts": agent["max_attempts"], "systemPrompt": agent["system_prompt"],
        },
        "skills": [{
            "code": item["code"], "name": item["name"], "version": item["version"],
            "content": item["content"],
        } for item in skills],
    }
    run_dir.mkdir(parents=True, exist_ok=True)
    write_json(run_dir / f"agent-snapshot-{agent_code}.json", snapshot)
    return prompt, timeout, agent


def studio_agent_args(args, agent):
    """Apply the Agent Center model override to a Codex command."""
    args = list(args)
    model = str(agent.get("default_model") or "").strip()
    if model and "--model" not in args and "-m" not in args:
        args[1:1] = ["--model", model]
    return args


def save_marketing_skill(db, body):
    ensure_marketing_schema(db)
    skill_id = str(body.get("id", ""))
    row = db.execute("SELECT * FROM marketing_skills WHERE id=?", (skill_id,)).fetchone()
    if not row:
        raise ValueError("技能不存在。")
    content = str(body.get("content", "")).strip()
    status = str(body.get("status", row["status"]))
    if not content or len(content) > 12000 or status not in {"DRAFT", "REVIEWING", "ACTIVE", "RETIRED"}:
        raise ValueError("技能内容或状态无效。")
    db.execute("""UPDATE marketing_skills SET content=?,version=version+1,status=?,priority=?,updated_at=?
        WHERE id=?""", (content, status, min(999, max(1, int(body.get("priority", row["priority"])))), now_iso(), skill_id))
    return dict(db.execute("SELECT * FROM marketing_skills WHERE id=?", (skill_id,)).fetchone())


def create_marketing_task(db, body):
    ensure_marketing_schema(db)
    job_id = str(body.get("job_id", ""))
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        raise ValueError("请选择已验收项目。")
    row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not row or row["status"] != "done":
        raise ValueError("只有最终试玩通过的项目才能创建运营任务。")
    build = f"build-{row['attempt']:03d}"
    if str(body.get("build", build)) != build:
        raise ValueError("已验收构建已变化，请刷新后重新创建。")
    platform = str(body.get("platform", "WECHAT")).strip().upper()
    if platform not in {"WECHAT", "XIAOHONGSHU", "GENERAL"}:
        raise ValueError("首版仅支持公众号、小红书和通用文章。")
    profile_ids = {
        "persona": str(body.get("persona_id", "")),
        "audience": str(body.get("audience_id", "")),
        "channel": str(body.get("channel_id", "")),
    }
    profiles = {}
    for kind, profile_id in profile_ids.items():
        profile = db.execute(
            "SELECT * FROM marketing_profiles WHERE id=? AND kind=? AND enabled=1", (profile_id, kind)
        ).fetchone()
        if kind != "channel" and not profile:
            raise ValueError("请选择有效的发布者人设和目标用户。")
        if profile:
            profiles[kind] = marketing_profile_payload(profile)
    catalog = marketing_source_catalog(row, build)
    available = {item["id"] for item in catalog}
    requested = body.get("source_ids")
    source_ids = [str(value) for value in requested] if isinstance(requested, list) else []
    source_ids = [value for value in source_ids if value in available]
    if not source_ids:
        source_ids = [item["id"] for item in catalog if item["public"]]
    if not source_ids:
        raise ValueError("当前构建没有可用于运营的证据资料。")
    instruction = str(body.get("instruction", "")).strip()
    if len(instruction) > 5000:
        raise ValueError("创作要求不能超过 5000 字。")
    task_id = uuid.uuid4().hex
    now = now_iso()
    db.execute("""INSERT INTO marketing_tasks
        (id,job_id,build,platform,objective,persona_id,audience_id,channel_id,instruction,source_ids,
         profile_snapshot,status,selected_topic,feedback,created_at,updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,'READY','','',?,?)""",
               (task_id, job_id, build, platform, str(body.get("objective", "项目展示")).strip()[:120],
                profile_ids["persona"], profile_ids["audience"], profile_ids["channel"] or None,
                instruction, json.dumps(source_ids, ensure_ascii=False),
                json.dumps(profiles, ensure_ascii=False), now, now))
    input_dir = Path(row["root"]) / "09_marketing" / build / "input" / task_id
    write_json(input_dir / "source-catalog.json", {"schema": 1, "build": build, "sources": catalog})
    write_json(input_dir / "persona-snapshot.json", profiles["persona"])
    write_json(input_dir / "audience-snapshot.json", profiles["audience"])
    if profiles.get("channel"):
        write_json(input_dir / "channel-snapshot.json", profiles["channel"])
    return task_id


def marketing_task_context(db, task_id):
    ensure_marketing_schema(db)
    if not re.fullmatch(r"[0-9a-f]{32}", str(task_id)):
        raise ValueError("运营任务标识无效。")
    task = db.execute("SELECT * FROM marketing_tasks WHERE id=?", (task_id,)).fetchone()
    if not task:
        raise ValueError("运营任务不存在。")
    row = db.execute("SELECT * FROM jobs WHERE id=?", (task["job_id"],)).fetchone()
    if not row:
        raise ValueError("任务关联的游戏项目不存在。")
    try:
        profiles = json.loads(task["profile_snapshot"] or "{}")
    except (TypeError, json.JSONDecodeError):
        profiles = {}
    if not profiles.get("persona") or not profiles.get("audience"):
        profiles = {}
        for kind, key in (("persona", "persona_id"), ("audience", "audience_id"), ("channel", "channel_id")):
            profile = db.execute("SELECT * FROM marketing_profiles WHERE id=?", (task[key],)).fetchone() if task[key] else None
            profiles[kind] = marketing_profile_payload(profile) if profile else None
    return task, row, profiles


def marketing_active_skills(db, agent_code, platform):
    rows = db.execute("""SELECT * FROM marketing_skills
        WHERE status='ACTIVE' AND (agent_code IS NULL OR agent_code='' OR agent_code=?)
        ORDER BY CASE type WHEN 'SHARED' THEN 1 WHEN 'AGENT_PRIVATE' THEN 2 WHEN 'PLATFORM' THEN 3 ELSE 4 END,
                 priority,code""", (agent_code,)).fetchall()
    return [dict(row) for row in rows if row["type"] != "PLATFORM" or row["platform"] == platform]


def marketing_source_context(row, build, source_ids):
    catalog = marketing_source_catalog(row, build)
    selected = [item for item in catalog if item["id"] in set(source_ids)]
    text_parts = []
    remaining = 48000
    for item in selected:
        path = Path(row["root"]) / item["path"]
        if path.suffix.lower() not in {".md", ".txt", ".json", ".log"} or remaining <= 0:
            continue
        try:
            content = path.read_text(encoding="utf-8", errors="replace")[:min(9000, remaining)]
        except OSError:
            continue
        remaining -= len(content)
        text_parts.append(f"\n--- 证据 {item['id']} · {item['label']} · {item['path']} ---\n{content}")
    return selected, "".join(text_parts)


def next_marketing_artifact_version(db, task_id, artifact_type):
    row = db.execute(
        "SELECT MAX(version) AS version FROM marketing_artifacts WHERE task_id=? AND type=?",
        (task_id, artifact_type),
    ).fetchone()
    return int(row["version"] or 0) + 1


def marketing_plan_markdown(data):
    lines = [f"# {data['title']}", "", "## 传播定位", "", data["positioning"], "",
             "## 目标用户洞察", "", data["audience_insight"], "", "## 核心信息", "", data["core_message"], ""]
    for topic in data["topics"]:
        lines.extend([f"## {topic['title']}", "", f"- 选题 ID：`{topic['id']}`", f"- 切入角度：{topic['angle']}",
                      f"- 用户价值：{topic['why_for_audience']}", f"- 封面方向：{topic['cover_direction']}",
                      f"- 证据：{', '.join(topic['evidence_ids']) or '无'}", "", "### 文章结构", ""])
        lines.extend(f"- {value}" for value in topic["outline"])
        if topic["risk_notes"]:
            lines.extend(["", "### 风险提示", "", *(f"- {value}" for value in topic["risk_notes"])])
        lines.append("")
    return "\n".join(lines)


def marketing_article_markdown(data):
    meta = [f"# {data['title']}", "", data["body"].strip(), "", "---", "",
            f"摘要：{data['summary']}", f"封面文案：{data['cover_copy']}",
            f"标签：{' '.join(data['tags'])}", f"证据：{', '.join(data['evidence_ids'])}", ""]
    if data["image_suggestions"]:
        meta.extend(["## 配图建议", "", *(f"- {value}" for value in data["image_suggestions"]), ""])
    return "\n".join(meta)


def run_marketing_agent(task_id, step):
    if step not in {"PLAN", "ARTICLE"}:
        raise ValueError("运营执行步骤无效。")
    codex = codex_executable()
    if not codex:
        raise ValueError("请安装并登录 Codex CLI，确认它在 PATH 中。")
    with closing(connect()) as db, db:
        ensure_marketing_schema(db)
        task, row, profiles = marketing_task_context(db, task_id)
        allowed = {"PLAN": {"READY", "REVISING", "FAILED", "STOPPED"}, "ARTICLE": {"PLAN_APPROVED", "FAILED", "STOPPED"}}
        if task["status"] not in allowed[step]:
            raise ValueError("当前运营任务状态不支持此操作。")
        agent_code = "marketing-planner" if step == "PLAN" else "article-writer"
        agent = db.execute("SELECT * FROM marketing_agents WHERE code=? AND enabled=1", (agent_code,)).fetchone()
        if not agent:
            raise ValueError("对应智能体已停用，请先在智能体中心启用。")
        source_ids = marketing_json(task["source_ids"], [])
        sources, source_text = marketing_source_context(row, task["build"], source_ids)
        skills = marketing_active_skills(db, agent_code, task["platform"])
        previous_plan = db.execute("""SELECT * FROM marketing_artifacts
            WHERE task_id=? AND type='PLAN' ORDER BY version DESC LIMIT 1""", (task_id,)).fetchone()
        if step == "ARTICLE" and (not previous_plan or previous_plan["status"] != "APPROVED"):
            raise ValueError("请先批准运营策划方案。")
        version = next_marketing_artifact_version(db, task_id, step)
        base = Path(row["root"]) / "09_marketing" / task["build"]
        run_id = uuid.uuid4().hex
        run_dir = base / "runs" / step.lower() / run_id
        output_dir = base / ("planning" if step == "PLAN" else "articles") / f"v{version:03d}"
        run_dir.mkdir(parents=True, exist_ok=True)
        output_dir.mkdir(parents=True, exist_ok=True)
        schema_path = run_dir / "output-schema.json"
        result_path = run_dir / "result.json"
        if step == "PLAN":
            schema = {
                "type": "object", "additionalProperties": False,
                "properties": {
                    "title": {"type": "string"}, "positioning": {"type": "string"},
                    "audience_insight": {"type": "string"}, "core_message": {"type": "string"},
                    "topics": {"type": "array", "minItems": 3, "maxItems": 8, "items": {
                        "type": "object", "additionalProperties": False,
                        "properties": {
                            "id": {"type": "string"}, "title": {"type": "string"},
                            "angle": {"type": "string"}, "why_for_audience": {"type": "string"},
                            "outline": {"type": "array", "items": {"type": "string"}},
                            "cover_direction": {"type": "string"},
                            "evidence_ids": {"type": "array", "items": {"type": "string"}},
                            "risk_notes": {"type": "array", "items": {"type": "string"}},
                        },
                        "required": ["id", "title", "angle", "why_for_audience", "outline", "cover_direction", "evidence_ids", "risk_notes"],
                    }},
                },
                "required": ["title", "positioning", "audience_insight", "core_message", "topics"],
            }
        else:
            schema = {
                "type": "object", "additionalProperties": False,
                "properties": {
                    "title": {"type": "string"},
                    "title_candidates": {"type": "array", "minItems": 3, "items": {"type": "string"}},
                    "summary": {"type": "string"}, "body": {"type": "string"},
                    "cover_copy": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "image_suggestions": {"type": "array", "items": {"type": "string"}},
                    "evidence_ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["title", "title_candidates", "summary", "body", "cover_copy", "tags", "image_suggestions", "evidence_ids"],
            }
        write_json(schema_path, schema)
        profile_text = json.dumps(profiles, ensure_ascii=False, indent=2)
        skill_text = "\n".join(f"### {item['code']} v{item['version']}\n{item['content']}" for item in skills)
        source_index = "\n".join(f"- {item['id']} | {item['label']} | {item['path']}" for item in sources)
        feedback = task["feedback"].strip()
        if step == "PLAN":
            instruction = (
                "请生成一份结构化运营策划。每个候选选题必须面向指定目标用户，并只引用下方证据索引中存在的 evidence_ids。"
                "事实不足时在 risk_notes 中说明，不得把旧版本、失败构建、创意建议或推测写成最终产品事实。"
                "封面只给方向，不生成图片。"
            )
            prior = ""
        else:
            plan_data = marketing_json(previous_plan["data"], {})
            selected = next((item for item in plan_data.get("topics", []) if item.get("id") == task["selected_topic"]), None)
            if not selected:
                raise ValueError("已选择的策划选题不存在，请重新批准策划方案。")
            instruction = (
                "请根据已批准选题写一篇完整中文文章。正文保持指定发布者人设，解释深度适合目标用户和平台。"
                "正文中的项目事实必须由选题证据或证据包支持；不得虚构耗时、数据、用户评价、上线状态、BUG 原因或测试结论。"
                "body 只放正文 Markdown，不重复输出元数据。"
            )
            prior = "\n\n已批准选题：\n" + json.dumps(selected, ensure_ascii=False, indent=2)
        prompt = (
            f"{agent['system_prompt']}\n\n{instruction}\n\n"
            f"项目：{row['title']}\n已验收构建：{task['build']}\n平台：{task['platform']}\n"
            f"内容目标：{task['objective']}\n本次创作要求：{task['instruction'] or '无额外要求'}\n"
            f"返工意见：{feedback or '无'}\n\n人设、受众和渠道快照：\n{profile_text}\n\n"
            f"本次启用技能：\n{skill_text}\n\n证据索引：\n{source_index}{prior}\n\n证据正文：{source_text}"
        )
        prompt_path = run_dir / "prompt.md"
        prompt_path.write_text(prompt, encoding="utf-8")
        snapshot = {
            "schema": 1, "taskId": task_id, "step": step, "build": task["build"],
            "agent": {"code": agent_code, "name": agent["name"], "systemPrompt": agent["system_prompt"]},
            "profiles": profiles,
            "skills": [{
                "id": item["id"], "code": item["code"], "name": item["name"],
                "type": item["type"], "platform": item["platform"],
                "version": item["version"], "content": item["content"],
            } for item in skills],
            "sources": sources, "instruction": task["instruction"], "feedback": feedback,
        }
        started_at = now_iso()
        db.execute("""INSERT INTO marketing_runs
            (id,task_id,step,agent_code,status,input_snapshot,output_data,prompt_path,log_path,error,started_at,finished_at)
            VALUES (?,?,?,?,? ,?,NULL,?,?,NULL,?,NULL)""",
                   (run_id, task_id, step, agent_code, "RUNNING", json.dumps(snapshot, ensure_ascii=False),
                    prompt_path.relative_to(Path(row["root"])).as_posix(),
                    (run_dir / "codex.log").relative_to(Path(row["root"])).as_posix(), started_at))
        db.execute("UPDATE marketing_tasks SET status=?,updated_at=? WHERE id=?",
                   ("PLANNING" if step == "PLAN" else "WRITING", started_at, task_id))

    TASK_CONTEXT.job_id = task_id
    set_main_agent_runtime("planning", "运营智能体工作中",
                           "正在生成运营策划。" if step == "PLAN" else "正在根据已批准选题撰写文章。",
                           started_at=time.time())
    try:
        run_command(["git", "init", "-q"], run_dir, run_dir / "codex.log", 20)
        image_args = []
        for item in sources:
            path = Path(row["root"]) / item["path"]
            if path.suffix.lower() in UI_IMAGE_SUFFIXES and len(image_args) < 8:
                image_args.extend(["-i", str(path)])
        run_command(studio_agent_args([
            codex, "-a", "never", "exec", "--sandbox", "read-only", "--json",
            "--output-schema", schema_path.name, "-o", result_path.name, *image_args, "-",
        ], dict(agent)), run_dir, run_dir / "codex.log", int(agent["timeout_seconds"]), prompt=prompt.encode("utf-8"))
        data = json.loads(result_path.read_text(encoding="utf-8"))
        if step == "PLAN":
            valid_ids = {item["id"] for item in sources}
            for topic in data.get("topics", []):
                topic["evidence_ids"] = [value for value in topic.get("evidence_ids", []) if value in valid_ids]
            markdown = marketing_plan_markdown(data)
            artifact_file = output_dir / "marketing-plan.md"
            write_json(output_dir / "marketing-plan.json", data)
            next_status = "PLAN_REVIEW"
            title = data["title"]
        else:
            valid_ids = {item["id"] for item in sources}
            data["evidence_ids"] = [value for value in data.get("evidence_ids", []) if value in valid_ids]
            markdown = marketing_article_markdown(data)
            artifact_file = output_dir / "article.md"
            write_json(output_dir / "article.json", data)
            next_status = "ARTICLE_REVIEW"
            title = data["title"]
        artifact_file.write_text(markdown, encoding="utf-8")
        with closing(connect()) as db, db:
            ensure_marketing_schema(db)
            artifact_id = uuid.uuid4().hex
            db.execute("""INSERT INTO marketing_artifacts
                (id,task_id,type,version,status,title,body,data,path,created_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)""",
                       (artifact_id, task_id, step, version, "REVIEW", title, markdown,
                        json.dumps(data, ensure_ascii=False), artifact_file.relative_to(Path(row["root"])).as_posix(), now_iso()))
            db.execute("UPDATE marketing_runs SET status='SUCCEEDED',output_data=?,finished_at=? WHERE id=?",
                       (json.dumps(data, ensure_ascii=False), now_iso(), run_id))
            db.execute("UPDATE marketing_tasks SET status=?,feedback='',updated_at=? WHERE id=?",
                       (next_status, now_iso(), task_id))
        set_main_agent_runtime("completed", "运营内容待确认",
                               "运营策划已生成，请选择选题。" if step == "PLAN" else "文章已生成，请审核。")
        return artifact_id
    except TaskCancelled as error:
        with closing(connect()) as db, db:
            ensure_marketing_schema(db)
            db.execute("UPDATE marketing_runs SET status='STOPPED',error=?,finished_at=? WHERE id=?",
                       (str(error), now_iso(), run_id))
            db.execute("UPDATE marketing_tasks SET status='STOPPED',updated_at=? WHERE id=?", (now_iso(), task_id))
        set_main_agent_runtime("failed", "运营生成已停止", "本轮没有创建新产物，旧版本保持不变。")
        raise ValueError("运营生成已停止，旧版本保持不变。") from error
    except (OSError, RuntimeError, subprocess.TimeoutExpired, json.JSONDecodeError, KeyError, TypeError) as error:
        with closing(connect()) as db, db:
            ensure_marketing_schema(db)
            db.execute("UPDATE marketing_runs SET status='FAILED',error=?,finished_at=? WHERE id=?",
                       (str(error), now_iso(), run_id))
            db.execute("UPDATE marketing_tasks SET status='FAILED',updated_at=? WHERE id=?", (now_iso(), task_id))
        set_main_agent_runtime("failed", "运营智能体执行失败", str(error))
        raise ValueError("运营智能体执行失败，请查看运行记录后重试。") from error
    finally:
        with TASK_PROCESS_LOCK:
            CANCELLED_TASKS.discard(task_id)
        if getattr(TASK_CONTEXT, "job_id", None) == task_id:
            del TASK_CONTEXT.job_id


def review_marketing_task(db, body):
    ensure_marketing_schema(db)
    task_id = str(body.get("task_id", ""))
    task = db.execute("SELECT * FROM marketing_tasks WHERE id=?", (task_id,)).fetchone()
    if not task:
        raise ValueError("运营任务不存在。")
    action = str(body.get("action", ""))
    feedback = str(body.get("feedback", "")).strip()
    now = now_iso()
    if action == "approve_plan" and task["status"] == "PLAN_REVIEW":
        artifact = db.execute("SELECT * FROM marketing_artifacts WHERE task_id=? AND type='PLAN' ORDER BY version DESC LIMIT 1", (task_id,)).fetchone()
        data = marketing_json(artifact["data"], {}) if artifact else {}
        topic_id = str(body.get("topic_id", ""))
        if not any(item.get("id") == topic_id for item in data.get("topics", [])):
            raise ValueError("请选择一个有效选题。")
        db.execute("UPDATE marketing_artifacts SET status='APPROVED' WHERE id=?", (artifact["id"],))
        db.execute("UPDATE marketing_tasks SET status='PLAN_APPROVED',selected_topic=?,feedback='',updated_at=? WHERE id=?",
                   (topic_id, now, task_id))
        artifact_id = artifact["id"]
    elif action == "revise_plan" and task["status"] == "PLAN_REVIEW":
        if not feedback:
            raise ValueError("请填写策划修改意见。")
        db.execute("UPDATE marketing_tasks SET status='REVISING',feedback=?,updated_at=? WHERE id=?", (feedback, now, task_id))
        artifact_id = None
    elif action == "approve_article" and task["status"] == "ARTICLE_REVIEW":
        artifact = db.execute("SELECT * FROM marketing_artifacts WHERE task_id=? AND type='ARTICLE' ORDER BY version DESC LIMIT 1", (task_id,)).fetchone()
        if not artifact:
            raise ValueError("文章产物不存在。")
        db.execute("UPDATE marketing_artifacts SET status='APPROVED' WHERE id=?", (artifact["id"],))
        db.execute("UPDATE marketing_tasks SET status='COMPLETED',feedback='',updated_at=? WHERE id=?", (now, task_id))
        artifact_id = artifact["id"]
    elif action == "revise_article" and task["status"] == "ARTICLE_REVIEW":
        if not feedback:
            raise ValueError("请填写文章修改意见。")
        db.execute("UPDATE marketing_tasks SET status='PLAN_APPROVED',feedback=?,updated_at=? WHERE id=?", (feedback, now, task_id))
        artifact_id = None
    else:
        raise ValueError("当前状态不支持此审核操作。")
    db.execute("INSERT INTO marketing_reviews (id,task_id,artifact_id,action,comment,created_at) VALUES (?,?,?,?,?,?)",
               (uuid.uuid4().hex, task_id, artifact_id, action, feedback, now))


def file_record(root, path, kind):
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return {
        "kind": kind,
        "path": path.relative_to(root).as_posix(),
        "bytes": path.stat().st_size,
        "sha256": digest.hexdigest(),
    }


def create_assignment(path, task_id, assignee, inputs, outputs, criteria):
    assignment = {
        "schema": 1, "task_id": task_id, "assigned_at": now_iso(),
        "coordinator": "主 Agent", "assignee": assignee,
        "inputs": inputs, "required_outputs": outputs,
        "acceptance_criteria": criteria, "status": "assigned",
    }
    write_json(path, assignment)
    return assignment


def main_agent_review(path, task_id, assignee, checks, summary):
    normalized = [{
        "criterion": item[0], "passed": bool(item[1]), "evidence": item[2],
    } for item in checks]
    passed = all(item["passed"] for item in normalized)
    report = {
        "schema": 1, "task_id": task_id, "reviewed_at": now_iso(),
        "reviewer": "主 Agent", "assignee": assignee,
        "result": "通过" if passed else "返工",
        "summary": summary if passed else "交付未满足全部验收条件，已阻断下游任务。",
        "checks": normalized,
        "defects": [item["criterion"] for item in normalized if not item["passed"]],
        "next_action": "派发下一阶段" if passed else "退回原岗位补齐缺失交付",
    }
    write_json(path, report)
    if not passed:
        raise RuntimeError("主 Agent 验收未通过：" + "、".join(report["defects"]))
    return report


def current_prd_version(row):
    root = Path(row["root"]) / "01_product" / "prd"
    versions = []
    for folder in root.glob("v*.*"):
        match = re.fullmatch(r"v(\d+)\.(\d+)", folder.name)
        approval = read_json(folder / "approval.json") or {}
        if (match and (folder / "PRD.md").is_file()
                and approval.get("status") == "approved"):
            versions.append((int(match.group(1)), int(match.group(2)), folder.name))
    return max(versions, default=(0, 0, None))[-1]


def latest_prd_version(row):
    root = Path(row["root"]) / "01_product" / "prd"
    versions = []
    for folder in root.glob("v*.*"):
        match = re.fullmatch(r"v(\d+)\.(\d+)", folder.name)
        approval = read_json(folder / "approval.json") or {}
        if (match and (folder / "PRD.md").is_file()
                and approval.get("status") in ("draft", "approved")):
            versions.append((int(match.group(1)), int(match.group(2)), folder.name))
    return max(versions, default=(0, 0, None))[-1]


def prd_versions(row):
    """Return PRD draft and approved versions for inline selection and preview."""
    root = Path(row["root"]) / "01_product" / "prd"
    versions = []
    for folder in root.glob("v*.*"):
        match = re.fullmatch(r"v(\d+)\.(\d+)", folder.name)
        document = folder / "PRD.md"
        approval = read_json(folder / "approval.json") or {}
        if not match or not document.is_file() or approval.get("status") not in ("draft", "approved"):
            continue
        versions.append({
            "version": folder.name,
            "brief": document.read_text(encoding="utf-8"),
            "changeSummary": approval.get("change_summary", ""),
            "approvedAt": approval.get("approved_at", ""),
            "status": approval.get("status"),
            "order": (int(match.group(1)), int(match.group(2))),
        })
    versions.sort(key=lambda item: item["order"], reverse=True)
    for item in versions:
        item.pop("order")
    return versions


def next_prd_version(row):
    current = latest_prd_version(row)
    if not current:
        return "v0.1"
    major, minor = map(int, current[1:].split("."))
    return f"v{major}.{minor + 1}"


PRD_BUSY_STATUSES = {
    "level_queued", "level_design", "main_review_level",
    "ui_queued", "ui_design", "main_review_ui", "ui_pages_queued", "ui_pages_design",
    "production_queued", "art_design", "asset_qa", "main_review_art", "motion_design", "main_review_motion", "audio_design", "main_review_audio",
    "queued", "develop", "main_review_develop", "build", "test", "main_review_qa",
}
STOPPABLE_TASK_STATUSES = PRD_BUSY_STATUSES | {"asset_repair_queued", "asset_repair"}


def generate_prd_revision(row, source_version, feedback, reference=None):
    """Use the Main Agent to turn chat feedback into a complete new PRD copy."""
    if not re.fullmatch(r"v\d+\.\d+", source_version):
        raise ValueError("所选 PRD 版本无效，请刷新后重试。")
    codex = codex_executable()
    if not codex:
        raise ValueError("请安装并登录 Codex CLI，确认它在 PATH 中。")
    source = Path(row["root"]) / "01_product" / "prd" / source_version / "PRD.md"
    if not source.is_file():
        raise ValueError("所选 PRD 版本不存在，请刷新后重试。")
    current_brief = source.read_text(encoding="utf-8")
    target_version = next_prd_version(row)
    run_dir = (Path(row["root"]) / "10_runs" / "prd" / target_version
               / ("revision-" + uuid.uuid4().hex[:8]))
    run_dir.mkdir(parents=True)
    schema = run_dir / "revision-schema.json"
    result = run_dir / "result.json"
    write_json(schema, {
        "type": "object",
        "properties": {"brief": {"type": "string"}},
        "required": ["brief"],
        "additionalProperties": False,
    })
    attachment_note = ("用户同时上传了一张参考图；将它作为补充语境，但不得凭空改变未提及的玩法。"
                       if reference else "本轮没有参考图。")
    prompt = (
        "你是休闲小游戏的主 Agent 和产品策划。请根据用户本轮修改意见，重写下面所选版本的完整 PRD。"
        "必须返回完整中文 Markdown 正文，而不是差异、建议、摘要或文件路径；保留用户没有要求修改的规则、"
        "页面、音画反馈、首版边界和验收条件，并让所有相关数字、解锁条件和验收标准保持一致。"
        "不要创建或修改任何文件。请在结构化结果的 brief 字段中返回新 PRD。\n"
        f"{project_profile_instruction(row)}\n{attachment_note}\n\n所选版本：{source_version}\n用户修改意见：\n{feedback}\n\n"
        f"原 PRD：\n{current_brief}"
    )
    prompt, agent_timeout, agent_config = studio_agent_execution("product-planner", prompt, run_dir, 180)
    (run_dir / "prompt.md").write_text(prompt, encoding="utf-8")
    run_command(["git", "init", "-q"], run_dir, run_dir / "codex.log", 20)
    image_args = ["-i", str(reference)] if reference else []
    started_at = time.time()
    set_main_agent_runtime(
        "planning", "主 Agent 正在修改产品文案",
        f"正在把对话意见应用到 {source_version}，并生成 {target_version}。", started_at=started_at,
    )
    try:
        run_command(studio_agent_args([
            codex, "-a", "never", "exec", "--sandbox", "read-only", "--json",
            "--output-schema", schema.name, "-o", result.name, *image_args, "-",
        ], agent_config), run_dir, run_dir / "codex.log", agent_timeout, prompt=prompt.encode("utf-8"))
        brief = json.loads(result.read_text(encoding="utf-8"))["brief"].strip()
    except subprocess.TimeoutExpired as error:
        message = "主 Agent 修改 PRD 超过 3 分钟仍未完成，请稍后重试。"
        set_main_agent_runtime("failed", "产品文案修改超时", message, started_at=started_at)
        raise ValueError(message) from error
    except TaskCancelled:
        set_main_agent_runtime("failed", "任务已手动停止", "本轮 PRD 修改已中断，旧版本保持不变。", started_at=started_at)
        raise
    except RuntimeError as error:
        message = "主 Agent 修改 PRD 失败，请检查 Codex 登录、网络和本次运行日志后重试。"
        set_main_agent_runtime("failed", "产品文案修改失败", message, started_at=started_at)
        raise ValueError(message) from error
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as error:
        message = "主 Agent 没有返回结构化的完整 PRD，请重试。"
        set_main_agent_runtime("failed", "产品文案修改失败", message, started_at=started_at)
        raise ValueError(message) from error
    if not brief or len(brief) > PRD_MAX_CHARS or not re.search(r"^#\s+\S+", brief, re.MULTILINE):
        message = "主 Agent 返回的 PRD 正文不完整，已阻止创建新版本。"
        set_main_agent_runtime("failed", "产品文案修改不完整", message, started_at=started_at)
        raise ValueError(message)
    return brief


def current_prd_path(row):
    version = current_prd_version(row)
    return Path(row["root"]) / "01_product" / "prd" / str(version) / "PRD.md" if version else None


def save_input_manifest(row):
    root = Path(row["root"])
    run, _, _, _ = folders(row)
    prd_version = current_prd_version(row)
    candidates = [
        (root / "01_product" / "prd" / str(prd_version) / "PRD.md", "prd"),
        (root / "01_product" / "prd" / str(prd_version) / "approval.json", "approval"),
        (root / "01_product" / "levels" / str(prd_version) / "LEVEL-DESIGN.md", "level_design"),
        (root / "01_product" / "levels" / str(prd_version) / "level-plan.json", "level_plan"),
        (root / "01_product" / "levels" / str(prd_version) / "level-change-plan.json", "level_change_plan"),
    ]
    graybox = development_build_mode(row) == "graybox"
    if not graybox:
        if row["design"]:
            candidates.append((Path(row["design"]), "approved_ui"))
        for directory, kind in (("03_assets", "art"), ("04_motion", "motion"), ("05_audio", "audio")):
            candidates.extend((path, kind) for path in sorted((root / directory).rglob("*")) if path.is_file())
    files = [record for path, kind in candidates if (record := file_record(root, path, kind))]
    manifest = {
        "schema": 1,
        "job_id": row["id"],
        "build": f"build-{row['attempt']:03d}",
        "created_at": now_iso(),
        "prd_version": prd_version,
        "development_mode": "graybox" if graybox else "standard",
        "ui_version": approved_ui_version(row),
        "feedback": row["feedback"],
        "files": files,
        "missing_optional_inputs": [] if graybox else [
            label for label, present in (
                ("UI 定稿", bool(row["design"])),
                ("独立美术素材", any(item["kind"] == "art" for item in files)),
                ("动画", any(item["kind"] == "motion" for item in files)),
                ("音频", any(item["kind"] == "audio" for item in files)),
            ) if not present
        ],
    }
    write_json(run / "input-manifest.json", manifest)
    return manifest


DEVELOPMENT_ART_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
AUDIO_SUFFIXES = {".wav", ".mp3", ".ogg", ".m4a"}
DEFAULT_AUDIO_TRACKS = {
    "btn_click.mp3", "popup_open.mp3", "select_item.mp3", "match_combo.mp3",
    "item_bomb.mp3", "coin_fly.mp3", "level_win.mp3", "bgm_main.mp3",
}


def normalize_default_audio_references(audio_events, audio_kit, audio_output):
    """Recognize explicit references to the frozen built-in masters."""
    if not isinstance(audio_events, dict) or not isinstance(audio_events.get("events"), list):
        return audio_events
    kit = Path(audio_kit).resolve()
    events = []
    for event in audio_events["events"]:
        if isinstance(event, dict):
            track = event.get("baseTrack")
            reference = str(event.get("sourceMaster", "")).strip()
            if (isinstance(track, str) and track in DEFAULT_AUDIO_TRACKS and reference
                    and (kit / track).is_file()
                    and (audio_output / reference).resolve() == kit / track):
                event = dict(event)
                event.pop("sourceMaster", None)
                event.pop("libraryRelativePath", None)
        events.append(event)
    return {**audio_events, "events": events}


def has_audio_library_selection(selection):
    return isinstance(selection, dict) and all(
        isinstance(selection.get(key), list) for key in ("candidatesReviewed", "selected", "rejected")
    )


def default_audio_event_errors(audio_events, audio_kit=DEFAULT_AUDIO_KIT, audio_output=None):
    """Validate intentional adaptations from either the CC0 kit or selected library masters."""
    errors = []
    source_manifest = read_json(Path(audio_kit) / "sources.json")
    available = set(source_manifest.get("tracks", {})) if isinstance(source_manifest, dict) else set()
    if available != DEFAULT_AUDIO_TRACKS:
        errors.append("default audio kit must contain the contracted eight tracks")
    events = audio_events.get("events", []) if isinstance(audio_events, dict) else []
    for index, event in enumerate(events):
        label = str(event.get("id", index)) if isinstance(event, dict) else str(index)
        if not isinstance(event, dict):
            errors.append(f"{label}: event must be an object")
            continue
        source_master = str(event.get("sourceMaster", "")).strip()
        if source_master and audio_output is not None:
            master = (Path(audio_output) / source_master).resolve()
            if (not master.is_relative_to(Path(audio_output).resolve()) or not master.is_file()
                    or master.suffix.lower() not in AUDIO_SUFFIXES):
                errors.append(f"{label}: sourceMaster must reference a copied library audio file")
            if not str(event.get("libraryRelativePath", "")).strip():
                errors.append(f"{label}: libraryRelativePath is required for reference-library audio")
            if not str(event.get("license", "")).strip():
                errors.append(f"{label}: license is required for reference-library audio")
        else:
            base_track = str(event.get("baseTrack", ""))
            if base_track not in available or not (Path(audio_kit) / base_track).is_file():
                errors.append(
                    f"{label}: use a copied sourceMaster or one of the eight default baseTrack files"
                )
        transform = event.get("transform")
        required_numbers = ("pitchSemitones", "playbackRate", "gainDb", "trimStartMs", "maxDurationMs", "fadeOutMs")
        if not isinstance(transform, dict) or any(
                type(transform.get(field)) not in (int, float) or not math.isfinite(transform[field])
                for field in required_numbers):
            errors.append(f"{label}: transform must contain all numeric tuning fields")
        elif not 0.5 <= float(transform["playbackRate"]) <= 2.0:
            errors.append(f"{label}: playbackRate must be between 0.5 and 2.0")
        elif not -12.0 <= float(transform["pitchSemitones"]) <= 12.0:
            errors.append(f"{label}: pitchSemitones must be between -12 and 12")
        elif not -24.0 <= float(transform["gainDb"]) <= 12.0:
            errors.append(f"{label}: gainDb must be between -24 and 12")
        elif any(float(transform[field]) < 0 for field in ("trimStartMs", "maxDurationMs", "fadeOutMs")):
            errors.append(f"{label}: trim and fade values cannot be negative")
        if not str(event.get("adaptationReason", "")).strip():
            errors.append(f"{label}: adaptationReason is required")
    return errors


def _atempo_filters(value):
    filters = []
    value = float(value)
    while value < 0.5:
        filters.append("atempo=0.5")
        value /= 0.5
    while value > 2.0:
        filters.append("atempo=2.0")
        value /= 2.0
    filters.append(f"atempo={value:.6f}")
    return filters


def render_adjusted_audio_clip(source, target, transform):
    """Render the designer's pitch, tempo, trim, fade and gain choices into a preview file."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg is required to render the tuned default audio kit")
    pitch_factor = 2 ** (float(transform["pitchSemitones"]) / 12.0)
    playback_rate = float(transform["playbackRate"])
    trim_start = max(0.0, float(transform["trimStartMs"]) / 1000.0)
    max_duration = max(0.0, float(transform["maxDurationMs"]) / 1000.0)
    fade_out = max(0.0, float(transform["fadeOutMs"]) / 1000.0)
    filters = [f"atrim=start={trim_start:.6f}" + (f":duration={max_duration:.6f}" if max_duration else "")]
    filters.extend([
        f"asetrate=44100*{pitch_factor:.8f}", "aresample=44100",
        *_atempo_filters(playback_rate / pitch_factor),
        f"volume={float(transform['gainDb']):.3f}dB",
    ])
    if max_duration and fade_out:
        filters.append(f"afade=t=out:st={max(0.0, max_duration - fade_out):.6f}:d={min(fade_out, max_duration):.6f}")
    target.parent.mkdir(parents=True, exist_ok=True)
    completed = subprocess.run(
        [ffmpeg, "-y", "-v", "error", "-i", str(source), "-af", ",".join(filters),
         "-ar", "44100", "-ac", "2", "-b:a", "192k", str(target)],
        capture_output=True, text=True, timeout=120, check=False,
    )
    if completed.returncode != 0 or not target.is_file() or target.stat().st_size == 0:
        raise RuntimeError(f"failed to render tuned audio {source.name}: {completed.stderr.strip()}")
    return target


def synthesize_audio_preview(path, event_id, sample_rate=44100):
    """Create a short original PCM preview when the audio agent has no licensed clip."""
    event = event_id.lower()
    duration = 0.42 if any(token in event for token in ("success", "complete", "win", "result")) else 0.22
    if any(token in event for token in ("fail", "invalid", "lose", "error")):
        frequencies = (260.0, 196.0)
    elif any(token in event for token in ("success", "complete", "win")):
        frequencies = (660.0, 880.0)
    elif any(token in event for token in ("swap", "move", "drag")):
        frequencies = (420.0, 560.0)
    else:
        frequencies = (720.0, 960.0)
    frame_count = max(1, int(sample_rate * duration))
    frames = bytearray()
    for index in range(frame_count):
        t = index / sample_rate
        progress = index / frame_count
        attack = min(1.0, progress / 0.04)
        decay = (1.0 - progress) ** 2.4
        split = 0 if len(frequencies) == 1 else min(len(frequencies) - 1, int(progress * len(frequencies)))
        frequency = frequencies[split]
        tone = math.sin(2 * math.pi * frequency * t)
        overtone = 0.22 * math.sin(2 * math.pi * frequency * 2 * t)
        value = int(max(-1.0, min(1.0, (tone + overtone) * attack * decay * 0.42)) * 32767)
        frames.extend(struct.pack("<h", value))
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(sample_rate)
        output.writeframes(bytes(frames))
    return path


@functools.lru_cache(maxsize=512)
def cached_audio_clip_duration(filename, modified_ns, size):
    """Probe immutable audio metadata once per file revision."""
    path = Path(filename)
    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as source:
                return round(source.getnframes() / source.getframerate(), 3)
        except (OSError, wave.Error, ZeroDivisionError):
            return None
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    try:
        completed = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True, text=True, timeout=20, check=False,
        )
        return round(float(completed.stdout.strip()), 3) if completed.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def audio_clip_duration(path):
    try:
        stat = path.stat()
    except OSError:
        return None
    return cached_audio_clip_duration(str(path.resolve()), stat.st_mtime_ns, stat.st_size)


def video_duration_seconds(path):
    """Read the real media duration so a truncated smoke clip cannot pass as full QA evidence."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe or not path.is_file():
        return None
    try:
        completed = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True, text=True, timeout=20, check=False,
        )
        if completed.returncode != 0:
            return None
        value = float(completed.stdout.strip())
        return round(value, 3) if math.isfinite(value) and value >= 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def ensure_audio_previews(audio_output, audio_events, audio_kit=None):
    """Guarantee every event has a local, listenable clip and explicit provenance."""
    clips = audio_output / "clips"
    clips.mkdir(parents=True, exist_ok=True)
    audio_kit = Path(audio_kit).resolve() if audio_kit else None
    source_manifest = read_json(audio_kit / "sources.json") if audio_kit else None
    track_metadata = source_manifest.get("tracks", {}) if isinstance(source_manifest, dict) else {}
    for event in audio_events.get("events", []):
        if not isinstance(event, dict):
            continue
        event_id = re.sub(r"[^a-z0-9_-]+", "_", str(event.get("id", "event")).lower()).strip("_") or "event"
        source_master = str(event.get("sourceMaster", "")).strip()
        master = (audio_output / source_master).resolve() if source_master else None
        if (master and master.is_relative_to(audio_output.resolve()) and master.is_file()
                and master.suffix.lower() in AUDIO_SUFFIXES):
            target = clips / f"{event_id}.mp3"
            render_adjusted_audio_clip(master, target, event["transform"])
            event["source"] = target.relative_to(audio_output).as_posix()
            event["generatedPreview"] = False
            event["renderedFromReferenceLibrary"] = True
            event["renderedFromDefaultKit"] = False
            continue
        base_track = str(event.get("baseTrack", ""))
        if audio_kit and base_track in track_metadata and (audio_kit / base_track).is_file():
            target = clips / f"{event_id}.mp3"
            render_adjusted_audio_clip(audio_kit / base_track, target, event["transform"])
            metadata = track_metadata[base_track]
            event["source"] = target.relative_to(audio_output).as_posix()
            event["generatedPreview"] = False
            event["renderedFromDefaultKit"] = True
            event["license"] = metadata.get("license", "CC0-1.0")
            event["sourceUrl"] = metadata.get("source", "")
            event["sourceAuthor"] = metadata.get("author", "")
            continue
        source_value = str(event.get("source", ""))
        source = (audio_output / source_value).resolve() if source_value and source_value != "missing" else None
        if (source and source.is_relative_to(audio_output.resolve()) and source.is_file()
                and source.suffix.lower() in AUDIO_SUFFIXES):
            event.setdefault("generatedPreview", False)
            event.setdefault("license", "agent-supplied; see audio-report.md")
            continue
        target = clips / f"{event_id}.wav"
        synthesize_audio_preview(target, event_id)
        event["source"] = target.relative_to(audio_output).as_posix()
        event["generatedPreview"] = True
        event["license"] = "procedural-original"
    audio_events["previewPolicy"] = (
        "renderedFromDefaultKit=true 表示试听文件由项目调音参数和内置 CC0 母版实际渲染；"
        "generatedPreview=true 仅用于未启用默认音效库的兼容流程。"
    )
    write_json(audio_output / "audio-events.json", audio_events)
    return audio_events


NINE_SLICE_SURFACE_TOKENS = (
    "plate", "panel", "track", "bar", "frame", "card_base", "card_panel",
)


def is_nine_slice_surface(asset_id):
    value = str(asset_id)
    if not value.startswith(("ui_", "modal_")):
        return False
    if any(token in value for token in ("composite", "icon", "round", "circle", "badge", "slot", "card_back")):
        return False
    return value.startswith("modal_") or "button" in value or any(
        token in value for token in NINE_SLICE_SURFACE_TOKENS
    )


def notes_request_nine_slice(notes):
    value = str(notes).lower()
    return any(token in value for token in ("九宫格", "nine-slice", "9-slice"))


def valid_nine_slice_insets(insets):
    return isinstance(insets, dict) and all(
        isinstance(insets.get(key), int) and insets[key] > 0
        for key in ("left", "right", "top", "bottom")
    )


def normalized_render_contract(asset_id, contract, dimensions=None):
    """Migrate legacy contracts whose prose says nine-slice but machine fields say sprite."""
    contract = contract if isinstance(contract, dict) else {}
    render_mode = contract.get("renderMode", "sprite")
    insets = contract.get("nineSlice")
    if notes_request_nine_slice(contract.get("notes", "")) and render_mode != "nine-slice":
        render_mode = "nine-slice"
    if render_mode == "nine-slice" and not valid_nine_slice_insets(insets) and dimensions:
        cap = max(1, min(dimensions) // 5)
        insets = {"left": cap, "right": cap, "top": cap, "bottom": cap}
    return render_mode, insets


def is_detached_fragment_sensitive(asset_id):
    value = str(asset_id)
    if is_nine_slice_surface(value) or value in {
            "icon_home", "level_node_current", "level_node_unlocked"}:
        return True
    return bool(re.fullmatch(r"level_\d{2}_(?:[a-z]\d+_item|category_[a-z])", value))


def approved_asset_contracts(row):
    """Return finalized art contracts, falling back to the preliminary UI contract."""
    version = approved_ui_version(row)
    if not version:
        return {}
    root = Path(row["root"])
    production_contract = root / "03_assets" / version / "production" / "required-assets.json"
    ui_contract = root / "02_ui" / version / "required-assets.json"
    manifest = read_json(production_contract if production_contract.is_file() else ui_contract) or {}
    contracts = {}
    for item in manifest.get("assets", []):
        if not isinstance(item, dict):
            continue
        asset_id = str(item.get("id", "")).strip()
        filename = str(item.get("filename", "")).strip()
        for key in (asset_id, Path(filename).stem if filename else ""):
            if key:
                contracts[key] = item
    return contracts


def stage_development_assets(row, production_input):
    """Copy the approved production package into the isolated development workspace."""
    root = Path(row["root"])
    version = approved_production_version(row)
    manifest = {"schema": 1, "version": version, "assets": []}
    if not version:
        write_json(production_input / "production-assets.json", manifest)
        return manifest
    source = root / "03_assets" / version / "production"
    target = production_input / "art-assets"
    contracts = approved_asset_contracts(row)
    contracted_paths = {
        str(contract.get("filename", "")).replace("\\", "/"): contract
        for contract in contracts.values()
        if (isinstance(contract, dict) and contract.get("delivery") == "file"
            and contract.get("required", True) and contract.get("filename"))
    }
    if contracted_paths:
        candidates = []
        for relative_name, contract in sorted(contracted_paths.items()):
            path = source / Path(relative_name)
            if not path.is_file():
                raise RuntimeError(f"已批准素材合同缺少正式文件：{relative_name}")
            candidates.append((path, contract))
    else:
        # Legacy approved packages did not carry a machine-readable contract.
        candidates = [(path, contracts.get(path.stem, {})) for path in sorted(source.rglob("*"))]
    for path, contract in candidates:
        if (not path.is_file() or path.suffix.lower() not in DEVELOPMENT_ART_SUFFIXES
                or path.name.startswith("_") or "preview" in path.stem.lower()):
            continue
        relative = path.relative_to(source)
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)
        asset_id = str(contract.get("id", "")).strip() or path.stem
        dimensions = png_dimensions(path) if path.suffix.lower() == ".png" else None
        render_mode, nine_slice = normalized_render_contract(asset_id, contract, dimensions)
        manifest["assets"].append({
            "assetId": asset_id,
            "source": path.relative_to(root).as_posix(),
            "input": destination.relative_to(production_input).as_posix(),
            "sha256": file_record(root, path, "art")["sha256"],
            "mustUse": contract.get("mustUse", (
                asset_id.startswith("item_") or bool(
                    re.fullmatch(r"level_\d{2}_[a-z]\d+_item", asset_id)
                )
            )),
            "delivery": contract.get("delivery", "file"),
            "required": contract.get("required", True),
            "notes": contract.get("notes", ""),
            "renderMode": render_mode,
            "nineSlice": nine_slice,
            "sourceSize": ({"width": dimensions[0], "height": dimensions[1]}
                           if dimensions else None),
            "sourceAspectRatio": (round(dimensions[0] / dimensions[1], 6)
                                  if dimensions and dimensions[1] else None),
        })
    motion_source = root / "04_motion" / version
    if motion_source.is_dir():
        shutil.copytree(motion_source, production_input / "motion", dirs_exist_ok=True)
    audio_source = root / "05_audio"
    if audio_source.is_dir() and has_files(audio_source):
        shutil.copytree(audio_source, production_input / "audio", dirs_exist_ok=True)
    write_json(production_input / "production-assets.json", manifest)
    return manifest


def stage_required_asset_contracts(source, target, production_manifest):
    """Keep the isolated UI contract consistent with the normalized production manifest."""
    required = read_json(source)
    if not isinstance(required, dict):
        shutil.copy2(source, target)
        return
    normalized = {
        item.get("assetId"): item
        for item in production_manifest.get("assets", [])
        if isinstance(item, dict) and item.get("assetId")
    }
    for item in required.get("assets", []):
        if not isinstance(item, dict):
            continue
        production = normalized.get(item.get("id"))
        if production:
            item["renderMode"] = production.get("renderMode", item.get("renderMode", "sprite"))
            item["nineSlice"] = production.get("nineSlice")
    write_json(target, required)


def write_development_handoff(row, production_input, production_manifest):
    """Write one explicit build contract instead of making the developer infer asset rules."""
    version = approved_ui_version(row) or "unknown"
    assets = production_manifest.get("assets", [])
    reference_guidance = (
        "补充读取 `reference-brief.md` 中的视觉与地图说明。"
        if (production_input / "reference-brief.md").is_file() else
        "本版没有单独的参考图说明，视觉与地图规范以已批准的定稿、`page-map.md` 和 `handoff.md` 为准。"
    )
    lines = [
        "# 开发 Agent 交接合同",
        "",
        f"- 批准 UI 版本：`{version}`",
        f"- UI 视觉验收门槛：`{UI_FIDELITY_THRESHOLD}%`",
        "- 首页基准：`approved-ui-screens/start.png`；游戏页基准：`approved-ui-screens/gameplay.png`（若目录不存在则使用 `approved-ui.*`）。",
        "- 本文件、批准 UI、素材清单和页面说明都是强制输入，不是灵感参考。",
        "",
        "## 开发前必须读取",
        "",
        "1. `approved-ui-screens/`：游戏首页、选关页、游戏页、胜负页的定稿画面。",
        "2. `page-map.md` 提供页面层级、玩法区和安全区。" + reference_guidance,
        "3. `asset-plan.md`、`required-assets.json` 与 `handoff.md`：素材身份、复用、状态、锚点和遮挡关系。",
        "4. `production-assets.json` 与 `art-assets/`：正式运行时素材及其哈希、尺寸和宽高比。",
        "5. `motion/`、`audio/`、`LEVEL-DESIGN.md` 与 `level-plan.json`：存在时必须接入。",
        "",
        "## UI 拼装硬规则",
        "",
        "- 以定稿图的坐标、尺寸、比例、间距、层级和安全区为准，不得只复刻颜色或使用相同素材。",
        "- HUD、标题、玩法棋盘、按钮、底部提示和弹窗不得移位、缺底板、重叠或超出安全区。",
        "- 合同中 mustUse=true 的品牌 Logo、手绘标题、立体描边字和结果页装饰字必须使用批准 PNG；禁止用系统字体、普通 Label 或近似字效替代。",
        "- 独立素材按可见主体确定缩放，保留宽高比；普通 Sprite 禁止 stretch。",
        "- 合同标记为 nine-slice 的按钮、底板、面板和进度槽必须使用九宫格，并严格采用合同给出的四边保护区。",
        "- 禁止把整张 UI 定稿铺底来伪装拼装完成；运行画面必须由真实节点和批准素材组成。",
        "- 开发完成后在 430×850 分别输出首页和进入关卡后的游戏页截图；任一页与对应定稿的视觉一致性低于 90% 都必须返工。",
        "- 关卡号、完成数、任务计数和开始/继续文案可随存档变化，但组件身份、样式、坐标、尺寸、结构和层级不得变化。",
        "",
        "## 素材接入记录",
        "",
        "每个正式素材必须写入 `assets/game/art/art-usage.json`，记录 assetId、源文件、目标文件、",
        "used/unused、Sprite/九宫格、适配方式、显示尺寸、使用节点和未使用原因。玩法 `item_*` 必须一一对应。",
        "",
        "| assetId | 输入文件 | 必须使用 | 交付 | 原始尺寸 | 渲染合同 | 说明 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for asset in assets:
        size = asset.get("sourceSize") or {}
        size_label = (f"{size.get('width')}×{size.get('height')}"
                      if size.get("width") and size.get("height") else "未记录")
        notes = str(asset.get("notes", "")).replace("|", "\\|").replace("\n", " ")
        render_mode = asset.get("renderMode", "sprite")
        insets = asset.get("nineSlice") or {}
        render_label = render_mode
        if render_mode == "nine-slice":
            render_label += (f" L{insets.get('left')}/R{insets.get('right')}"
                             f"/T{insets.get('top')}/B{insets.get('bottom')}")
        lines.append(
            f"| `{asset.get('assetId', '')}` | `{asset.get('input', '')}` | "
            f"{'是' if asset.get('mustUse') else '按页面需要'} | `{asset.get('delivery', '')}` | "
            f"{size_label} | `{render_label}` | {notes} |"
        )
    lines.extend([
        "",
        "## 完成定义",
        "",
        "只有工程可构建、正式素材接入校验通过、核心操作可用，并且 QA 视觉一致性达到 90% 且无关键布局缺陷，",
        "该构建才可以提交用户最终试玩。",
        "",
    ])
    target = production_input / "DEVELOPMENT-HANDOFF.md"
    target.write_text("\n".join(lines), encoding="utf-8")
    return target


def validate_development_asset_usage(production_manifest, workspace):
    expected_assets = production_manifest.get("assets", [])
    if not expected_assets:
        return {"schema": 1, "passed": True, "expected": 0, "used": 0, "unused": 0, "defects": []}
    usage_path = workspace / "assets" / "game" / "art" / "art-usage.json"
    usage = read_json(usage_path) or {}
    entries = usage.get("assets") if isinstance(usage, dict) else None
    defects = []
    if not isinstance(entries, list):
        entries = []
        defects.append("缺少 assets/game/art/art-usage.json 的 assets 清单")
    indexed = {item.get("assetId"): item for item in entries if isinstance(item, dict) and item.get("assetId")}
    destinations = {}
    for expected in expected_assets:
        asset_id = expected["assetId"]
        item = indexed.get(asset_id)
        if not item:
            defects.append(f"{asset_id} 未记录使用或未使用状态")
            continue
        status = item.get("status")
        if status not in ("used", "unused"):
            defects.append(f"{asset_id} 状态必须是 used 或 unused")
            continue
        if expected.get("mustUse") and status != "used":
            defects.append(f"{asset_id} 是强制使用素材，不能标记为未使用")
        if status == "unused":
            if not str(item.get("reason", "")).strip():
                defects.append(f"{asset_id} 未使用但没有说明原因")
            reason = str(item.get("reason", "")).lower()
            if expected.get("delivery") == "file" and any(
                    word in reason for word in ("程序绘制", "代码绘制", "graphics", "draw")):
                defects.append(f"{asset_id} 是正式图片，不得以程序绘制替代")
            continue
        render_mode = item.get("renderMode")
        expected_render_mode = expected.get("renderMode")
        if expected_render_mode and render_mode != expected_render_mode:
            defects.append(f"{asset_id} renderMode must match the approved asset contract: {expected_render_mode}")
        if render_mode == "nine-slice":
            expected_insets = expected.get("nineSlice")
            if expected_insets and item.get("nineSlice") != expected_insets:
                defects.append(f"{asset_id} nine-slice insets must match the approved asset contract")
        if render_mode not in ("sprite", "nine-slice"):
            defects.append(f"{asset_id} 必须声明 renderMode 为 sprite 或 nine-slice，不能用程序图形替代")
        if render_mode == "sprite" and item.get("preserveAspect") is not True:
            defects.append(f"{asset_id} 作为普通 Sprite 必须保持原图比例")
        fit_mode = item.get("fitMode")
        if render_mode == "sprite" and fit_mode not in ("native", "contain", "cover"):
            defects.append(f"{asset_id} 的 fitMode 必须是 native、contain 或 cover，禁止 stretch")
        source_ratio = expected.get("sourceAspectRatio")
        display_size = item.get("displaySize")
        if (render_mode == "sprite" and source_ratio and isinstance(display_size, dict)
                and display_size.get("width") and display_size.get("height")
                and fit_mode == "native"):
            display_ratio = float(display_size["width"]) / float(display_size["height"])
            if abs(display_ratio / float(source_ratio) - 1) > 0.12:
                defects.append(f"{asset_id} 的显示尺寸改变了原图比例")
        destination_value = str(item.get("destination", ""))
        destination = (workspace / destination_value).resolve()
        if not destination_value or not destination.is_relative_to(workspace.resolve()) or not destination.is_file():
            defects.append(f"{asset_id} 的工程目标文件不存在")
            continue
        digest = hashlib.sha256(destination.read_bytes()).hexdigest()
        if digest != expected["sha256"]:
            defects.append(f"{asset_id} 的工程文件与批准素材哈希不一致")
        if not item.get("usedBy"):
            defects.append(f"{asset_id} 没有记录使用节点或脚本")
        destinations.setdefault(destination_value.casefold(), []).append(asset_id)
    for destination, asset_ids in destinations.items():
        item_ids = [asset_id for asset_id in asset_ids if asset_id.startswith("item_")]
        if len(item_ids) > 1:
            defects.append("多个玩法物品共用同一目标文件：" + "、".join(item_ids))
    report = {
        "schema": 1,
        "passed": not defects,
        "expected": len(expected_assets),
        "used": sum(1 for item in entries if isinstance(item, dict) and item.get("status") == "used"),
        "unused": sum(1 for item in entries if isinstance(item, dict) and item.get("status") == "unused"),
        "defects": defects,
    }
    return report


def record_run(row, stage, note, outcome="running", **extra):
    run, _, _, _ = folders(row)
    path = run / "run.json"
    if path.is_file():
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            record = {}
    else:
        record = {}
    stamp = now_iso()
    record.update({
        "schema": 1,
        "task_id": f"{row['id']}:development:build-{row['attempt']:03d}",
        "job_id": row["id"],
        "build": f"build-{row['attempt']:03d}",
        "attempt": row["attempt"],
        "stage": stage,
        "role": STAGE_ROLES.get(stage, "主 Agent"),
        "status": outcome,
        "skill": "cocos-game-development",
        "prompt_version": "development-v1",
        "started_at": record.get("started_at", stamp),
        "updated_at": stamp,
        **extra,
    })
    record.setdefault("timeline", []).append({
        "time": stamp, "stage": stage, "role": record["role"], "status": outcome, "note": note,
    })
    write_json(path, record)
    return record


def save_review(row, result, summary, defects=None, retest=None, visual_fidelity=None,
                recording_seconds=None):
    root = Path(row["root"])
    run, _, build, qa = folders(row)
    evidence = [path for path in (
        build / "game" / "index.html", qa / "test.log", qa / "preview.png",
        qa / "preview-9x16.png", qa / "preview-gameplay.png", qa / "preview.webm",
        qa / "visual-fidelity.json", qa / "visual-fidelity-start.json",
        qa / "visual-fidelity-gameplay.json",
        *(qa / name for name in gameplay_qa.EVIDENCE),
        run / "result.json",
    ) if path.is_file()]
    report = {
        "schema": 1,
        "job_id": row["id"],
        "build": f"build-{row['attempt']:03d}",
        "qa_attempt": "01",
        "reviewed_at": now_iso(),
        "reviewers": ["QA Agent", "主 Agent"],
        "result": result,
        "summary": summary,
        "defects": defects or [],
        "impact": "当前构建" if defects else "无已知阻塞项",
        "retest": retest or ["用户试玩核心操作", "检查 UI、动效与声音反馈"],
        "evidence": [path.relative_to(root).as_posix() for path in evidence],
        "coverage": [
            "页面加载", "画布可见", "430×850 长屏", "430×764 标准 9:16",
            f"430×850 连续录制至少 {QA_RECORDING_SECONDS} 秒",
            "启动期 JavaScript 异常",
            *([] if not qa_requires_ui_fidelity(row) else ["与批准 UI 的同尺寸视觉一致性"]),
        ],
        "not_covered": [
            "完整玩法正确性", "操作手感和反馈质量", "音频采集",
            *(["正式 UI 与素材视觉一致性"] if not qa_requires_ui_fidelity(row) else []),
        ],
    }
    regression = read_json(qa / "gameplay-regression.json") or {}
    if regression.get("status") == "passed":
        report["coverage"].append("固定关卡与种子的核心操作、胜利和失败回放")
    else:
        report["not_covered"].append("自动玩法回归")
    if regression:
        report["gameplayRegression"] = {key: regression.get(key) for key in ("status", "levelVersion", "planSha256")}
    if visual_fidelity:
        report["visualFidelity"] = {
            "score": visual_fidelity.get("score"),
            "threshold": visual_fidelity.get("threshold", UI_FIDELITY_THRESHOLD),
            "passed": visual_fidelity.get("passed", False),
            "skipped": visual_fidelity.get("skipped", False),
            "criticalDefects": visual_fidelity.get("criticalDefects", []),
        }
    if recording_seconds is not None:
        report["recording"] = {
            "seconds": recording_seconds,
            "minimumSeconds": QA_RECORDING_SECONDS,
            "passed": recording_seconds >= QA_RECORDING_SECONDS,
        }
    write_json(qa / "review.json", report)
    return report


def read_json(path):
    try:
        # Windows PowerShell 5 的 UTF-8 输出常带 BOM；Agent 交付文件必须可直接读取。
        return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else None
    except (OSError, json.JSONDecodeError):
        return None


def required_asset_manifest_errors(manifest, enforce_surface_heuristics=True):
    """Validate the PRD/UI asset contract before artwork can be accepted."""
    if not isinstance(manifest, dict) or manifest.get("schema") != 1:
        return ["required-assets.json 缺少 schema=1"]
    assets = manifest.get("assets")
    if not isinstance(assets, list) or not assets:
        return ["required-assets.json 必须包含非空 assets 数组"]
    errors = []
    seen_ids = set()
    seen_files = set()
    for index, item in enumerate(assets, 1):
        label = f"第 {index} 项"
        if not isinstance(item, dict):
            errors.append(f"{label}不是对象")
            continue
        asset_id = item.get("id", "")
        delivery = item.get("delivery", "")
        filename = item.get("filename", "")
        source = item.get("source", "")
        must_use = item.get("mustUse")
        if not isinstance(asset_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", asset_id):
            errors.append(f"{label}缺少合法英文 id")
        elif asset_id in seen_ids:
            errors.append(f"素材 id 重复：{asset_id}")
        else:
            seen_ids.add(asset_id)
        if any(token in str(asset_id) for token in ("..", "*", "～")):
            errors.append(f"素材范围未逐项展开：{asset_id}")
        if delivery not in ("file", "code", "reuse"):
            errors.append(f"{asset_id or label} 的 delivery 必须是 file、code 或 reuse")
        if source not in ("prd", "ui", "both"):
            errors.append(f"{asset_id or label} 的 source 必须是 prd、ui 或 both")
        if must_use is not None and not isinstance(must_use, bool):
            errors.append(f"{asset_id or label} 的 mustUse 必须是布尔值")
        if delivery == "file":
            if (not isinstance(filename, str) or Path(filename).name != filename
                    or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*\.png", filename)):
                errors.append(f"{asset_id or label} 缺少合法 PNG filename")
            elif filename in seen_files:
                errors.append(f"素材文件名重复：{filename}")
            else:
                seen_files.add(filename)
            dimensions = item.get("dimensions")
            if (dimensions is not None
                    and (not isinstance(dimensions, list) or len(dimensions) != 2
                         or any(not isinstance(value, int) or value <= 0 for value in dimensions))):
                errors.append(f"{asset_id or label} dimensions must be [positive_width, positive_height]")
            if (enforce_surface_heuristics
                    and (is_nine_slice_surface(asset_id)
                         or notes_request_nine_slice(item.get("notes", "")))):
                if item.get("renderMode") != "nine-slice":
                    errors.append(f"{asset_id or label} must declare renderMode=nine-slice")
                insets = item.get("nineSlice")
                if not valid_nine_slice_insets(insets):
                    errors.append(f"{asset_id or label} must declare positive nineSlice insets")
    return errors


def ui_render_contract_targets(manifest):
    """Return UI surfaces that the art agent must explicitly classify after seeing every page."""
    return {
        str(item.get("id")): item
        for item in manifest.get("assets", [])
        if (isinstance(item, dict) and item.get("delivery") == "file"
            and str(item.get("id", "")).startswith(("ui_", "modal_")))
    }


def render_contract_review_errors(original_manifest, reviewed_manifest, analysis, *, delivery_folder=None):
    """Validate the art agent's visual nine-slice review without trusting names or prose alone."""
    if not isinstance(original_manifest, dict) or not isinstance(reviewed_manifest, dict):
        return ["九宫格复核缺少原始或修订后的素材合同"]
    errors = required_asset_manifest_errors(reviewed_manifest, enforce_surface_heuristics=False)
    original_assets = {
        str(item.get("id")): item for item in original_manifest.get("assets", [])
        if isinstance(item, dict) and item.get("id")
    }
    reviewed_assets = {
        str(item.get("id")): item for item in reviewed_manifest.get("assets", [])
        if isinstance(item, dict) and item.get("id")
    }
    if set(original_assets) != set(reviewed_assets):
        errors.append("素材 Agent 九宫格复核不得新增、删除或改名素材")
    immutable_fields = ("filename", "delivery", "source", "required", "dimensions")
    for asset_id in sorted(set(original_assets) & set(reviewed_assets)):
        before, after = original_assets[asset_id], reviewed_assets[asset_id]
        for field in immutable_fields:
            if before.get(field) != after.get(field):
                if (field == "dimensions" and delivery_folder is not None
                        and before.get("filename") == after.get("filename")
                        and valid_art_source_dimensions(before, after.get(field), delivery_folder)):
                    continue
                errors.append(f"{asset_id} 九宫格复核不得修改 {field}")
        # Only delivered bitmap files have a Cocos sprite rendering contract.
        # Code-driven animation/effects and reuse-only aliases intentionally do
        # not declare renderMode or nineSlice.
        if after.get("delivery") != "file":
            continue
        render_mode = after.get("renderMode")
        insets = after.get("nineSlice")
        if render_mode not in ("sprite", "nine-slice"):
            errors.append(f"{asset_id} renderMode 必须为 sprite 或 nine-slice")
        elif render_mode == "nine-slice" and not valid_nine_slice_insets(insets):
            errors.append(f"{asset_id} 九宫格必须提供有效的四边保护区")
        elif render_mode == "sprite" and insets is not None:
            errors.append(f"{asset_id} 普通 Sprite 的 nineSlice 必须为 null")

    if not isinstance(analysis, dict):
        errors.append("缺少 nine-slice-analysis.json")
        return errors
    reviewed_pages = analysis.get("reviewedPages")
    required_pages = {"start.png", "level-select.png", "gameplay.png", "result-win.png", "result-lose.png"}
    if not isinstance(reviewed_pages, list) or not required_pages.issubset(set(reviewed_pages)):
        errors.append("九宫格复核必须查看首页、选关页、游戏页和两个结果页")
    decisions = analysis.get("decisions")
    if not isinstance(decisions, list):
        errors.append("nine-slice-analysis.json 缺少 decisions 数组")
        return errors
    decision_map = {
        str(item.get("assetId")): item for item in decisions
        if isinstance(item, dict) and item.get("assetId")
    }
    if len(decision_map) != len([
            item for item in decisions if isinstance(item, dict) and item.get("assetId")]):
        errors.append("nine-slice-analysis.json 存在重复素材决策")
    targets = ui_render_contract_targets(reviewed_manifest)
    missing = sorted(set(targets) - set(decision_map))
    if missing:
        errors.append("九宫格复核漏掉 UI 素材：" + "、".join(missing))
    allowed_axes = {"none", "horizontal", "vertical", "both"}
    for asset_id, contract in targets.items():
        decision = decision_map.get(asset_id)
        if not decision:
            continue
        if decision.get("renderMode") != contract.get("renderMode"):
            errors.append(f"{asset_id} 分析结论与 required-assets.json 不一致")
        if not isinstance(decision.get("reason"), str) or not decision["reason"].strip():
            errors.append(f"{asset_id} 缺少可审计的九宫格判定理由")
        usage_screens = decision.get("usageScreens")
        if not isinstance(usage_screens, list):
            errors.append(f"{asset_id} 缺少页面使用记录")
        elif any(screen not in required_pages for screen in usage_screens):
            errors.append(f"{asset_id} usageScreens 包含未知页面")
        if not isinstance(decision.get("protectedRegions"), list):
            errors.append(f"{asset_id} 缺少需保护的边角、描边或装饰记录")
        axes = decision.get("stretchAxes")
        if axes not in allowed_axes:
            errors.append(f"{asset_id} stretchAxes 无效")
        center_safe = decision.get("centerStretchSafe")
        if not isinstance(center_safe, bool):
            errors.append(f"{asset_id} 缺少 centerStretchSafe 判断")
        if contract.get("renderMode") == "nine-slice":
            if axes == "none" or center_safe is not True:
                errors.append(f"{asset_id} 中央区域不可安全拉伸，不能标为九宫格")
            if decision.get("nineSlice") != contract.get("nineSlice"):
                errors.append(f"{asset_id} 分析保护区与素材合同不一致")
            dimensions = contract.get("dimensions")
            insets = contract.get("nineSlice") or {}
            if isinstance(dimensions, list) and len(dimensions) == 2:
                if insets.get("left", 0) + insets.get("right", 0) >= dimensions[0]:
                    errors.append(f"{asset_id} 左右保护区没有留下可拉伸中心")
                if insets.get("top", 0) + insets.get("bottom", 0) >= dimensions[1]:
                    errors.append(f"{asset_id} 上下保护区没有留下可拉伸中心")
        elif decision.get("nineSlice") is not None:
            errors.append(f"{asset_id} 普通 Sprite 的分析保护区必须为 null")
    return errors


def required_asset_files(manifest):
    return [item["filename"] for item in manifest.get("assets", [])
            if isinstance(item, dict) and item.get("delivery") == "file"
            and item.get("required", True)]


def missing_required_assets(manifest, folder):
    return [name for name in required_asset_files(manifest) if not (folder / name).is_file()]


def failed_required_asset_files(manifest, *error_groups):
    """Return contracted files explicitly named by pixel-validation errors."""
    contracted = sorted(
        (str(name).replace("\\", "/") for name in required_asset_files(manifest)),
        key=len,
        reverse=True,
    )
    failed = set()
    for group in error_groups:
        for error in group or []:
            message = str(error).replace("\\", "/").strip()
            for filename in contracted:
                # Validators use both English punctuation (``file.png: ...``)
                # and localized prose (``file.png 尺寸为 ...``).  The filename is
                # already an exact contracted path and candidates are checked longest
                # first, so any message beginning with it identifies that asset.
                if message.startswith(filename):
                    failed.add(filename)
                    break
    return failed


def ui_asset_qa_errors(report, output, manifest):
    """Validate the independent pre-development UI asset QA deliverable."""
    errors = []
    output = Path(output)
    if not isinstance(report, dict) or report.get("schema") != 1:
        return ["ui-asset-qa.json 缺少 schema=1"]
    if not isinstance(report.get("passed"), bool):
        errors.append("ui-asset-qa.json 缺少布尔 passed")
    reviewed_pages = report.get("reviewedPages")
    if not isinstance(reviewed_pages, list) or set(reviewed_pages) != set(UI_ASSET_QA_PAGES):
        errors.append("UI 素材 QA 必须逐页验收首页、选关页、游戏页、胜利页和失败页")

    contracted_ids = {
        str(item.get("id", ""))
        for item in (manifest.get("assets", []) if isinstance(manifest, dict) else [])
        if isinstance(item, dict) and item.get("delivery") == "file" and item.get("required", True)
    }
    checked_ids = report.get("checkedAssetIds")
    if not isinstance(checked_ids, list):
        errors.append("UI 素材 QA 缺少 checkedAssetIds")
    else:
        missing_checks = sorted(contracted_ids - {str(value) for value in checked_ids})
        if missing_checks:
            errors.append("UI 素材 QA 未覆盖正式素材：" + "、".join(missing_checks))

    checks = report.get("checks")
    if not isinstance(checks, list) or not checks:
        errors.append("UI 素材 QA 缺少结构化 checks")
    defects = report.get("defects")
    if not isinstance(defects, list):
        errors.append("UI 素材 QA 缺少 defects 数组")
        defects = []
    for index, defect in enumerate(defects, 1):
        if not isinstance(defect, dict):
            errors.append(f"UI 素材 QA 第 {index} 个缺陷不是对象")
            continue
        for key in ("id", "severity", "page", "expected", "actual", "evidence", "assetIds"):
            if key not in defect:
                errors.append(f"UI 素材 QA 缺陷 {index} 缺少 {key}")
        if defect.get("severity") not in ("blocking", "major", "minor"):
            errors.append(f"UI 素材 QA 缺陷 {index} severity 无效")
        if defect.get("page") not in UI_ASSET_QA_PAGES:
            errors.append(f"UI 素材 QA 缺陷 {index} 未绑定五张批准页面之一")
        asset_ids = defect.get("assetIds")
        severity = str(defect.get("severity", ""))
        if not isinstance(asset_ids, list) or not asset_ids:
            errors.append(f"UI 素材 QA 缺陷 {index} 引用了合同外素材")
        elif severity in ("blocking", "major") and any(
                str(value) not in contracted_ids for value in asset_ids):
            errors.append(f"UI 素材 QA 缺陷 {index} 引用了合同外素材")
        elif severity == "minor":
            # Minor observations may describe optional production layers that
            # exist in the formal package but are intentionally excluded from
            # the required contract. They cannot block or enter repairTargets,
            # but the referenced PNG must exist in this run's frozen QA input.
            qa_art = output.parent / "input" / "qa-art"
            missing_optional = [
                str(value) for value in asset_ids
                if str(value) not in contracted_ids
                and not (qa_art / f"{value}.png").is_file()
            ]
            if missing_optional:
                errors.append(f"UI 素材 QA 缺陷 {index} 引用了不存在的可选素材")
        evidence = str(defect.get("evidence", ""))
        evidence_path = (output / evidence).resolve() if evidence else None
        if (not evidence_path or not evidence_path.is_relative_to(output.resolve())
                or not evidence_path.is_file()):
            errors.append(f"UI 素材 QA 缺陷 {index} 缺少有效证据")

    gate_asset_ids = ui_asset_qa_gate_asset_ids(report)
    repair_targets = report.get("repairTargets")
    if not isinstance(repair_targets, list):
        errors.append("UI 素材 QA 缺少 repairTargets 数组")
        repair_targets = []
    for target in repair_targets:
        if (not isinstance(target, dict) or str(target.get("assetId", "")) not in contracted_ids
                or not str(target.get("reason", "")).strip()):
            errors.append("UI 素材 QA repairTargets 必须指向合同内素材并说明原因")
        elif str(target.get("assetId", "")) not in gate_asset_ids:
            errors.append("UI 素材 QA repairTargets 只能包含 blocking/major 直接关联素材")
    has_blocking_defects = any(
        isinstance(item, dict) and item.get("severity") in ("blocking", "major")
        for item in defects
    )
    if has_blocking_defects and not repair_targets:
        errors.append("UI 素材 QA 未通过时必须给出可执行的 repairTargets")
    if report.get("passed") is True and has_blocking_defects:
        errors.append("UI 素材 QA 存在 blocking/major 缺陷却错误标记为通过")
    if report.get("passed") is False and not has_blocking_defects:
        errors.append("UI 素材 QA 只有 minor 缺陷时必须通过，minor 不得阻断生产流程")

    for page in UI_ASSET_QA_PAGES:
        preview = output / "assembly" / page
        dimensions = png_dimensions(preview)
        if not dimensions or min(dimensions) <= 0:
            errors.append(f"UI 素材 QA 缺少可解码拼装预览：assembly/{page}")
    if not str(report.get("summary", "")).strip():
        errors.append("UI 素材 QA 缺少 summary")
    return errors


def reusable_ui_asset_qa_report(output, manifest, source_directories):
    """Return a still-current passing QA report so a blocked run can resume cheaply."""
    output = Path(output)
    report_path = output / "ui-asset-qa.json"
    report = read_json(report_path)
    if not isinstance(report, dict) or report.get("passed") is not True:
        return None
    if ui_asset_qa_errors(report, output, manifest):
        return None
    try:
        report_mtime = report_path.stat().st_mtime
    except OSError:
        return None
    for directory in source_directories:
        directory = Path(directory)
        if not directory.is_dir():
            return None
        for source in directory.rglob("*"):
            if not source.is_file() or source.suffix.lower() not in (".png", ".json"):
                continue
            try:
                if source.stat().st_mtime > report_mtime:
                    return None
            except OSError:
                return None
    return report


def png_dimensions(path):
    """Read PNG width and height without adding an image-library dependency."""
    try:
        with path.open("rb") as stream:
            header = stream.read(24)
        if (len(header) != 24 or header[:8] != b"\x89PNG\r\n\x1a\n"
                or header[12:16] != b"IHDR"):
            return None
        return struct.unpack(">II", header[16:24])
    except OSError:
        return None


def decoded_png(path):
    """Decode ordinary 8-bit, non-interlaced PNG pixels for deterministic comparisons."""
    try:
        data = path.read_bytes()
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            return None
        cursor = 8
        width = height = bit_depth = color_type = interlace = None
        palette = b""
        palette_alpha = b""
        idat = bytearray()
        while cursor + 12 <= len(data):
            length = struct.unpack(">I", data[cursor:cursor + 4])[0]
            if cursor + 12 + length > len(data):
                return None
            chunk_type = data[cursor + 4:cursor + 8]
            chunk = data[cursor + 8:cursor + 8 + length]
            cursor += 12 + length
            if chunk_type == b"IHDR" and len(chunk) == 13:
                width, height, bit_depth, color_type, _, _, interlace = struct.unpack(
                    ">IIBBBBB", chunk
                )
            elif chunk_type == b"PLTE":
                palette = bytes(chunk)
            elif chunk_type == b"tRNS":
                palette_alpha = bytes(chunk)
            elif chunk_type == b"IDAT":
                idat.extend(chunk)
            elif chunk_type == b"IEND":
                break
        channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color_type)
        if (not width or not height or bit_depth != 8 or interlace != 0
                or channels is None or not idat):
            return None
        raw = zlib.decompress(bytes(idat))
        stride = width * channels
        if len(raw) != (stride + 1) * height:
            return None
        rows = []
        offset = 0
        prior = bytearray(stride)
        for _ in range(height):
            filter_type = raw[offset]
            source = raw[offset + 1:offset + 1 + stride]
            offset += stride + 1
            row = bytearray(stride)
            for index, value in enumerate(source):
                left = row[index - channels] if index >= channels else 0
                up = prior[index]
                upper_left = prior[index - channels] if index >= channels else 0
                if filter_type == 0:
                    predictor = 0
                elif filter_type == 1:
                    predictor = left
                elif filter_type == 2:
                    predictor = up
                elif filter_type == 3:
                    predictor = (left + up) // 2
                elif filter_type == 4:
                    estimate = left + up - upper_left
                    distances = (abs(estimate - left), abs(estimate - up), abs(estimate - upper_left))
                    predictor = (left, up, upper_left)[distances.index(min(distances))]
                else:
                    return None
                row[index] = (value + predictor) & 255
            rows.append(bytes(row))
            prior = row
        return {
            "width": width, "height": height, "color_type": color_type,
            "channels": channels, "palette": palette,
            "palette_alpha": palette_alpha, "rows": rows,
        }
    except (OSError, ValueError, zlib.error, struct.error):
        return None


def png_rgba_pixel(image, x, y):
    """Return a normalized RGBA tuple from decoded_png output."""
    color_type = image["color_type"]
    channels = image["channels"]
    row = image["rows"][y]
    offset = x * channels
    if color_type == 0:
        value = row[offset]
        return value, value, value, 255
    if color_type == 2:
        return row[offset], row[offset + 1], row[offset + 2], 255
    if color_type == 3:
        index = row[offset]
        palette_offset = index * 3
        palette = image["palette"]
        if palette_offset + 2 >= len(palette):
            raise ValueError("PNG palette index is out of range")
        alpha = image["palette_alpha"][index] if index < len(image["palette_alpha"]) else 255
        return palette[palette_offset], palette[palette_offset + 1], palette[palette_offset + 2], alpha
    if color_type == 4:
        value = row[offset]
        return value, value, value, row[offset + 1]
    return row[offset], row[offset + 1], row[offset + 2], row[offset + 3]


def asset_repair_diff(original, repaired):
    """Measure decoded pixel changes so re-encoding alone cannot count as a repair."""
    before = decoded_png(original)
    after = decoded_png(repaired)
    if before is None or after is None:
        raise RuntimeError("返修图片必须是可校验的 8 位非交错 PNG。")
    before_size = (before["width"], before["height"])
    after_size = (after["width"], after["height"])
    if before_size != after_size:
        return {
            "sameDimensions": False, "originalSize": list(before_size),
            "repairedSize": list(after_size), "changedPixels": None,
            "changedRatio": None, "alphaChangedPixels": None, "diffBounds": None,
        }
    changed = alpha_changed = 0
    min_x, min_y = before["width"], before["height"]
    max_x = max_y = -1
    for y in range(before["height"]):
        for x in range(before["width"]):
            old_pixel = png_rgba_pixel(before, x, y)
            new_pixel = png_rgba_pixel(after, x, y)
            if old_pixel != new_pixel:
                changed += 1
                min_x, min_y = min(min_x, x), min(min_y, y)
                max_x, max_y = max(max_x, x), max(max_y, y)
            if old_pixel[3] != new_pixel[3]:
                alpha_changed += 1
    total = before["width"] * before["height"]
    return {
        "sameDimensions": True, "originalSize": list(before_size),
        "repairedSize": list(after_size), "changedPixels": changed,
        "changedRatio": changed / total, "alphaChangedPixels": alpha_changed,
        "diffBounds": [min_x, min_y, max_x, max_y] if changed else None,
    }


def validate_asset_repair_candidate(original, repaired, repair_method):
    """Enforce structural and scope constraints before any repaired asset is published."""
    if original.suffix.lower() != ".png" or repaired.suffix.lower() != ".png":
        raise RuntimeError("当前返修验收只允许可逐像素校验的 PNG 素材。")
    metrics = asset_repair_diff(original, repaired)
    if repair_method in ("edge-cleanup", "local-inpaint") and not metrics["sameDimensions"]:
        raise RuntimeError("局部返修不得改变画布尺寸。")
    if metrics["sameDimensions"] and not metrics["changedPixels"]:
        raise RuntimeError("返修图与原图的可见像素完全相同。")
    if (repair_method in ("edge-cleanup", "local-inpaint")
            and metrics["changedRatio"] is not None and metrics["changedRatio"] > 0.35):
        raise RuntimeError("局部返修改动超过画布的 35%，疑似整体重绘，已阻止覆盖正式素材。")
    metrics.update({"schema": 1, "repairMethod": repair_method, "passed": True})
    return metrics


def review_asset_repair_visual(row, original, repaired, request, run, workspace):
    """Use an independent vision pass to verify the reported defect is actually gone."""
    schema = run / "asset-repair-review.schema.json"
    schema.write_text(json.dumps(ASSET_REPAIR_REVIEW_SCHEMA, ensure_ascii=False), encoding="utf-8")
    output = workspace / "asset-repair-review.json"
    prompt = (
        "你是独立的小游戏素材返修验收 Agent。第一张图是返修前原图，第二张图是返修候选图。"
        "只做审查，不得修改任何图片。请在高倍观察下逐条核对用户意见是否真正解决，尤其检查缺线、"
        "断边、圆角闭合、透明边缘、意外重绘、缩放裁切、颜色和阴影漂移。"
        f"用户意见：{request.get('message', '')}\n"
        f"返修方式：{request.get('repairMethodLabel', request.get('repairMethod', 'auto'))}\n"
        "仅当用户指出的缺陷已清晰消失、非目标区域保持一致且没有新瑕疵时，passed、"
        "requestSatisfied、unchangedRegionsPreserved、artifactFree 才能全部为 true。"
        "如果目标线条仍缺失、过细、断裂或与相邻轮廓不连续，必须判定失败并在 defects 中说明。"
    )
    codex = codex_executable()
    if not codex:
        raise RuntimeError("找不到 Codex CLI，无法执行独立视觉验收。")
    prompt, qa_timeout, agent_config = studio_agent_execution("qa", prompt, run)
    run_command(
        studio_agent_args([codex, "-a", "never", "exec", "--skip-git-repo-check", "--sandbox", "workspace-write", "--json",
         "--output-schema", str(schema), "-o", str(output),
         "-i", str(original), "-i", str(repaired), "-"], agent_config),
        workspace, run / "asset-repair-review.log", qa_timeout,
        prompt=prompt.encode("utf-8"),
    )
    review = read_json(output)
    required = ("passed", "requestSatisfied", "unchangedRegionsPreserved", "artifactFree")
    if not isinstance(review, dict) or not all(isinstance(review.get(key), bool) for key in required):
        raise RuntimeError("独立视觉验收没有返回有效的结构化结论。")
    passed = all(review[key] for key in required) and not review.get("defects")
    if not passed:
        defects = "；".join(str(item) for item in review.get("defects", []) if str(item).strip())
        raise RuntimeError("返修视觉验收未通过：" + (defects or str(review.get("summary", "目标缺陷仍未解决"))))
    return review


def review_ui_page_semantics(screens, page_map, run, workspace):
    """Visually verify that the four UI files represent four distinct page roles."""
    names = ("start.png", "level-select.png", "gameplay.png", "result-win.png", "result-lose.png")
    paths = [screens / name for name in names]
    schema = workspace / ".ui-page-review.schema.json"
    output = workspace / ".ui-page-review.json"
    schema.write_text(json.dumps(UI_PAGE_SEMANTIC_REVIEW_SCHEMA, ensure_ascii=False), encoding="utf-8")
    page_map_text = page_map.read_text(encoding="utf-8")[:12000] if page_map.is_file() else ""
    prompt = (
        "你是独立的小游戏页面语义验收 Agent。五张图按顺序分别是 start、level-select、gameplay、result-win、result-lose。"
        "只做审查，不得修改图片。start 必须是真正的游戏首页/主菜单：能看到游戏标题或品牌、明确的开始/继续主按钮，"
        "并可有选关、设置或音效入口；不得把开局原图观察、关卡内 HUD 或局内操作界面冒充首页。"
        "只要 start 出现正在运行的倒计时、拼图棋盘、关卡内状态 HUD、胜负弹窗，或与 gameplay 基本同构，homeIsMenu 必须为 false。"
        "level-select 必须是可用的选关页：有返回首页入口、关卡列表或地图、清晰的当前/已解锁/未解锁状态，并至少覆盖首版 10 关；"
        "不得只放一个选择关卡按钮或把游戏页冒充选关页。gameplay 必须能看懂并执行核心操作；result-win 与 result-lose 必须是清晰不同的成功和失败结算状态，且都有下一步入口。"
        "五页要沿用同一画风、配色和组件语言。文件存在、命名正确或 page-map 自称正确都不能代替视觉证据。"
        "只有五项布尔检查全为 true 且 defects 为空时 passed 才能为 true。"
        "\n\n页面说明（仅作辅助，若与图片冲突以图片为准）：\n" + page_map_text
    )
    codex = codex_executable()
    if not codex:
        raise RuntimeError("找不到 Codex CLI，无法执行 UI 页面语义验收。")
    image_args = [part for path in paths for part in ("-i", str(path))]
    prompt, qa_timeout, agent_config = studio_agent_execution("qa", prompt, run)
    run_command(
        studio_agent_args([codex, "-a", "never", "exec", "--skip-git-repo-check", "--sandbox", "workspace-write", "--json",
         "--output-schema", str(schema), "-o", str(output), *image_args, "-"], agent_config),
        workspace, run / "ui-page-review.log", qa_timeout, prompt=prompt.encode("utf-8"),
    )
    review = read_json(output)
    keys = ("homeIsMenu", "levelSelectIsUsable", "gameplayIsPlayable", "resultPagesAreDistinct", "visualLanguageConsistent")
    if (not isinstance(review, dict) or not isinstance(review.get("passed"), bool)
            or not all(isinstance(review.get(key), bool) for key in keys)
            or not isinstance(review.get("defects"), list)):
        raise RuntimeError("UI 页面语义验收没有返回有效的结构化结论。")
    defects = [str(item).strip() for item in review["defects"] if str(item).strip()]
    review["passed"] = all(review[key] for key in keys) and not defects
    review["defects"] = defects
    write_json(run / "ui-page-review.json", review)
    return review


def review_ui_visual_fidelity(reference, actual, qa, workspace, report_name="visual-fidelity"):
    """Compare the rendered game with the approved UI and enforce the 90% gate."""
    report_name = re.sub(r"[^a-z0-9_-]+", "-", str(report_name).lower()).strip("-") or "visual-fidelity"
    output = qa / f"{report_name}.json"
    reference_size = png_dimensions(reference) if reference.suffix.lower() == ".png" else None
    actual_size = png_dimensions(actual) if actual.suffix.lower() == ".png" else None
    if reference_size and actual_size and reference_size != actual_size:
        review = {
            "schema": 1,
            "threshold": UI_FIDELITY_THRESHOLD,
            "score": 0,
            "passed": False,
            "layoutMatch": False,
            "hierarchyMatch": False,
            "assetPlacementMatch": False,
            "safeAreaMatch": False,
            "summary": "构建截图尺寸与批准 UI 不一致，无法进行同尺寸视觉验收。",
            "criticalDefects": [
                f"批准 UI 为 {reference_size[0]}×{reference_size[1]}，构建截图为 {actual_size[0]}×{actual_size[1]}。"
            ],
            "reference": reference.name,
            "actual": actual.name,
        }
        write_json(output, review)
        return review
    schema = workspace / f".{report_name}.schema.json"
    schema.write_text(json.dumps(UI_FIDELITY_REVIEW_SCHEMA, ensure_ascii=False), encoding="utf-8")
    temporary_output = workspace / f".{report_name}-review.json"
    temporary_output.unlink(missing_ok=True)
    prompt = (
        "你是独立的小游戏 UI 视觉 QA Agent。第一张图是用户批准的 UI 定稿，第二张图是同尺寸的当前构建截图。"
        "只做审查，不得修改图片。以定稿为唯一基准，逐项比较整体构图、HUD 坐标与尺寸、标题、按钮、"
        "玩法棋盘、卡槽/底板、角色和物品位置、间距、层级、文字可读性及手机安全区。"
        "素材相同但坐标、比例、底板、层级或留白明显不同，不能视为一致。"
        "不得因背景颜色接近或文件能加载而提高分数。score 是 0 到 100 的整体视觉一致性百分比；"
        f"只有 score>={UI_FIDELITY_THRESHOLD}、四项 Match 全部为 true 且 criticalDefects 为空时 passed 才能为 true。"
        "标题或 HUD 重叠、核心面板/卡槽缺失、玩法区大幅移位、主体比例明显错误、大片异常空白、"
        "关键元素被裁切，任一项都属于关键缺陷，必须低于门槛。"
        "关卡编号、完成数量、任务计数和继续/开始文案等动态数据允许随当前存档变化；"
        "只要对应组件的身份、样式、坐标、尺寸和层级一致，不应仅因动态文字值不同而扣分。"
    )
    codex = codex_executable()
    if not codex:
        review = {
            "schema": 1, "threshold": UI_FIDELITY_THRESHOLD, "score": 0, "passed": False,
            "layoutMatch": False, "hierarchyMatch": False,
            "assetPlacementMatch": False, "safeAreaMatch": False,
            "summary": "独立视觉验收未能启动，按失败处理。",
            "criticalDefects": ["找不到 Codex CLI，无法执行 UI 视觉一致性验收。"],
            "reference": reference.name, "actual": actual.name,
        }
        write_json(output, review)
        temporary_output.unlink(missing_ok=True)
        schema.unlink(missing_ok=True)
        return review
    try:
        prompt, qa_timeout, agent_config = studio_agent_execution("qa", prompt, qa)
        run_command(
            studio_agent_args([codex, "-a", "never", "exec", "--skip-git-repo-check", "--sandbox", "workspace-write", "--json",
             "--output-schema", str(schema), "-o", str(temporary_output),
             "-i", str(reference), "-i", str(actual), "-"], agent_config),
            workspace, qa / f"{report_name}.log", qa_timeout,
            prompt=prompt.encode("utf-8"),
        )
    except Exception as exc:
        review = {
            "schema": 1,
            "threshold": UI_FIDELITY_THRESHOLD,
            "score": 0,
            "passed": False,
            "layoutMatch": False,
            "hierarchyMatch": False,
            "assetPlacementMatch": False,
            "safeAreaMatch": False,
            "summary": "独立视觉验收未能完成，按失败处理。",
            "criticalDefects": [f"UI 视觉验收不可用：{exc}"],
            "reference": reference.name,
            "actual": actual.name,
        }
        write_json(output, review)
        temporary_output.unlink(missing_ok=True)
        schema.unlink(missing_ok=True)
        return review
    review = read_json(temporary_output)
    match_keys = ("layoutMatch", "hierarchyMatch", "assetPlacementMatch", "safeAreaMatch")
    if (not isinstance(review, dict) or not isinstance(review.get("score"), int)
            or not all(isinstance(review.get(key), bool) for key in match_keys)
            or not isinstance(review.get("criticalDefects"), list)):
        raise RuntimeError("UI 视觉一致性验收没有返回有效的结构化结论。")
    score = max(0, min(100, review["score"]))
    defects = [str(item).strip() for item in review["criticalDefects"] if str(item).strip()]
    review.update({
        "schema": 1,
        "threshold": UI_FIDELITY_THRESHOLD,
        "score": score,
        "passed": score >= UI_FIDELITY_THRESHOLD and all(review[key] for key in match_keys) and not defects,
        "criticalDefects": defects,
        "reference": reference.name,
        "actual": actual.name,
    })
    write_json(output, review)
    temporary_output.unlink(missing_ok=True)
    schema.unlink(missing_ok=True)
    return review


def combine_ui_page_fidelity(page_reviews):
    """Require every approved page to independently pass the visual fidelity gate."""
    reviews = {str(name): review for name, review in page_reviews.items() if isinstance(review, dict)}
    scores = [int(review.get("score", 0)) for review in reviews.values()]
    defects = []
    for page_name, review in reviews.items():
        defects.extend(
            f"{page_name}：{defect}" for defect in review.get("criticalDefects", []) if str(defect).strip()
        )
        if not review.get("passed") and not review.get("criticalDefects"):
            defects.append(f"{page_name}：视觉一致性 {review.get('score', 0)}%，低于门槛。")
    passed = bool(reviews) and all(review.get("passed") for review in reviews.values())
    return {
        "schema": 2,
        "threshold": UI_FIDELITY_THRESHOLD,
        "score": min(scores, default=0),
        "passed": passed,
        "summary": "；".join(
            f"{name} {review.get('score', 0)}%（{'通过' if review.get('passed') else '不通过'}）"
            for name, review in reviews.items()
        ),
        "criticalDefects": defects,
        "pages": reviews,
    }


def png_alpha_metrics(path, include_components=False, include_asymmetry=True):
    """Return alpha occupancy and bounds for ordinary 8-bit, non-interlaced PNG sprites."""
    try:
        with Image.open(path) as source:
            rgba = source.convert("RGBA")
        alpha = rgba.getchannel("A")
        width, height = rgba.size
        histogram = alpha.histogram()
        transparent = sum(histogram[:250])
        visible = sum(histogram[17:])
        mask = alpha.point([0] * 17 + [255] * 239)
        bounds = mask.getbbox()
        if not visible or bounds is None:
            return None
        min_x, min_y, max_x_exclusive, max_y_exclusive = bounds
        max_x, max_y = max_x_exclusive - 1, max_y_exclusive - 1
        horizontal_union = horizontal_mismatches = 0
        if include_asymmetry:
            visible_bytes = mask.tobytes()
            mirrored_width = (max_x - min_x + 1) // 2
            for y in range(min_y, max_y + 1):
                row_offset = y * width
                for delta_x in range(mirrored_width):
                    left_visible = visible_bytes[row_offset + min_x + delta_x]
                    right_visible = visible_bytes[row_offset + max_x - delta_x]
                    if left_visible or right_visible:
                        horizontal_union += 1
                        if bool(left_visible) != bool(right_visible):
                            horizontal_mismatches += 1
        components = []
        if include_components:
            scale = max(1, math.ceil(max(width, height) / 160))
            component_width = math.ceil(width / scale)
            component_height = math.ceil(height / scale)
            if scale > 1:
                sampled = mask.resize(
                    (component_width, component_height), Image.Resampling.BOX,
                ).point(lambda value: 255 if value else 0)
            else:
                sampled = mask
            component_mask = bytearray(1 if value else 0 for value in sampled.tobytes())
            for start in range(len(component_mask)):
                if not component_mask[start]:
                    continue
                stack = [start]
                component_mask[start] = 0
                size = 0
                while stack:
                    current = stack.pop()
                    size += 1
                    x, y = current % component_width, current // component_width
                    for next_y in range(max(0, y - 1), min(component_height, y + 2)):
                        row_offset = next_y * component_width
                        for next_x in range(max(0, x - 1), min(component_width, x + 2)):
                            neighbor = row_offset + next_x
                            if component_mask[neighbor]:
                                component_mask[neighbor] = 0
                                stack.append(neighbor)
                components.append(size * scale * scale)
            components.sort(reverse=True)
        total = width * height
        return {
            "width": width, "height": height,
            "visible_ratio": visible / total,
            "transparent_ratio": transparent / total,
            "bounds": (min_x, min_y, max_x, max_y),
            "bounds_width_ratio": (max_x - min_x + 1) / width,
            "bounds_height_ratio": (max_y - min_y + 1) / height,
            "center_offset_x": abs((min_x + max_x + 1) / 2 - width / 2) / width,
            "center_offset_y": abs((min_y + max_y + 1) / 2 - height / 2) / height,
            "horizontal_alpha_asymmetry": horizontal_mismatches / max(1, horizontal_union),
            "component_sizes": components,
        }
    except (OSError, ValueError):
        pass
    try:
        data = path.read_bytes()
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            return None
        cursor = 8
        width = height = bit_depth = color_type = interlace = None
        idat = bytearray()
        palette_alpha = b""
        while cursor + 12 <= len(data):
            length = struct.unpack(">I", data[cursor:cursor + 4])[0]
            chunk_type = data[cursor + 4:cursor + 8]
            chunk = data[cursor + 8:cursor + 8 + length]
            cursor += 12 + length
            if chunk_type == b"IHDR" and len(chunk) == 13:
                width, height, bit_depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", chunk)
            elif chunk_type == b"IDAT":
                idat.extend(chunk)
            elif chunk_type == b"tRNS":
                palette_alpha = bytes(chunk)
            elif chunk_type == b"IEND":
                break
        channels = {3: 1, 4: 2, 6: 4}.get(color_type)
        if (not width or not height or bit_depth != 8 or interlace != 0
                or channels is None or not idat):
            return None
        raw = zlib.decompress(bytes(idat))
        stride = width * channels
        if len(raw) != (stride + 1) * height:
            return None
        rows = []
        offset = 0
        prior = bytearray(stride)
        for _ in range(height):
            filter_type = raw[offset]
            source = raw[offset + 1:offset + 1 + stride]
            offset += stride + 1
            row = bytearray(stride)
            for index, value in enumerate(source):
                left = row[index - channels] if index >= channels else 0
                up = prior[index]
                upper_left = prior[index - channels] if index >= channels else 0
                if filter_type == 0:
                    predictor = 0
                elif filter_type == 1:
                    predictor = left
                elif filter_type == 2:
                    predictor = up
                elif filter_type == 3:
                    predictor = (left + up) // 2
                elif filter_type == 4:
                    estimate = left + up - upper_left
                    distances = (abs(estimate - left), abs(estimate - up), abs(estimate - upper_left))
                    predictor = (left, up, upper_left)[distances.index(min(distances))]
                else:
                    return None
                row[index] = (value + predictor) & 255
            rows.append(row)
            prior = row
        visible = transparent = 0
        visible_mask = bytearray(width * height)
        min_x, min_y, max_x, max_y = width, height, -1, -1
        for y, row in enumerate(rows):
            for x in range(width):
                if color_type == 6:
                    alpha = row[x * channels + 3]
                elif color_type == 4:
                    alpha = row[x * channels + 1]
                else:
                    palette_index = row[x]
                    alpha = palette_alpha[palette_index] if palette_index < len(palette_alpha) else 255
                if alpha < 250:
                    transparent += 1
                if alpha > 16:
                    visible += 1
                    visible_mask[y * width + x] = 1
                    min_x, min_y = min(min_x, x), min(min_y, y)
                    max_x, max_y = max(max_x, x), max(max_y, y)
        if not visible:
            return None
        horizontal_union = 0
        horizontal_mismatches = 0
        mirrored_width = (max_x - min_x + 1) // 2
        for y in range(min_y, max_y + 1):
            row_offset = y * width
            for delta_x in range(mirrored_width):
                left_visible = visible_mask[row_offset + min_x + delta_x]
                right_visible = visible_mask[row_offset + max_x - delta_x]
                if left_visible or right_visible:
                    horizontal_union += 1
                    if left_visible != right_visible:
                        horizontal_mismatches += 1
        total = width * height
        components = []
        if include_components:
            for start in range(width * height):
                if not visible_mask[start]:
                    continue
                stack = [start]
                visible_mask[start] = 0
                size = 0
                while stack:
                    current = stack.pop()
                    size += 1
                    x, y = current % width, current // width
                    for next_y in range(max(0, y - 1), min(height, y + 2)):
                        row_offset = next_y * width
                        for next_x in range(max(0, x - 1), min(width, x + 2)):
                            neighbor = row_offset + next_x
                            if visible_mask[neighbor]:
                                visible_mask[neighbor] = 0
                                stack.append(neighbor)
                components.append(size)
            components.sort(reverse=True)
        return {
            "width": width, "height": height,
            "visible_ratio": visible / total,
            "transparent_ratio": transparent / total,
            "bounds": (min_x, min_y, max_x, max_y),
            "bounds_width_ratio": (max_x - min_x + 1) / width,
            "bounds_height_ratio": (max_y - min_y + 1) / height,
            "center_offset_x": abs((min_x + max_x + 1) / 2 - width / 2) / width,
            "center_offset_y": abs((min_y + max_y + 1) / 2 - height / 2) / height,
            "horizontal_alpha_asymmetry": horizontal_mismatches / max(1, horizontal_union),
            "component_sizes": components,
        }
    except (OSError, ValueError, zlib.error, struct.error):
        return None


def required_asset_visual_errors(manifest, folder):
    """Reject transparent sprite deliverables that are tiny, off-center, flat, or clipped."""
    errors = []
    for item in manifest.get("assets", []):
        if (not isinstance(item, dict) or item.get("delivery") != "file"
                or not item.get("required", True)):
            continue
        # The material agent appends visual usage evidence to the notes.  Display
        # sizes in that review are not source-PNG contracts, so only inspect the
        # original contract note that precedes the review marker.
        notes = str(item.get("notes", "")).split(
            "\u4e5d\u5bab\u683c\u5ba1\u67e5\uff1a", 1,
        )[0]
        asset_id = str(item.get("id", Path(item.get("filename", "")).stem))
        surface_tokens = ("button", "plate", "panel", "track", "bar", "card", "frame", "slot", "badge")
        surface_asset = asset_id.startswith("ui_") and any(token in asset_id for token in surface_tokens)
        # The finalized material review is authoritative. File-name heuristics
        # are only a fallback before the art agent has inspected all UI pages.
        nine_slice_surface = item.get("renderMode") == "nine-slice"
        fragment_sensitive = is_detached_fragment_sensitive(asset_id)
        allow_sparse_canvas = item.get("allowSparseCanvas") is True
        expects_transparency = "\u900f\u660e" in notes and "\u4e0d\u900f\u660e" not in notes
        if item.get("alphaMode") == "opaque":
            expects_transparency = False
        elif item.get("alphaMode") == "transparent":
            expects_transparency = True
        if not expects_transparency and not surface_asset and not fragment_sensitive:
            continue
        filename = item.get("filename", "")
        path = folder / filename
        if not path.is_file():
            continue
        metrics = png_alpha_metrics(
            path,
            include_components=surface_asset or fragment_sensitive,
            include_asymmetry=nine_slice_surface,
        )
        if metrics is None:
            errors.append(f"{filename}: cannot verify an 8-bit transparent PNG")
            continue
        component_sizes = metrics.get("component_sizes", [])
        if (surface_asset and len(component_sizes) > 1
                and component_sizes[1] >= max(16, round(sum(component_sizes) * 0.01))):
            errors.append(f"{filename}: UI surface contains a detached visible fragment")
        elif fragment_sensitive and len(component_sizes) > 1:
            component_ratio = component_sizes[1] / sum(component_sizes)
            if (component_sizes[1] >= max(16, round(sum(component_sizes) * 0.003))
                    and component_ratio <= 0.20):
                errors.append(f"{filename}: sprite contains a detached visible fragment")
        if nine_slice_surface and metrics["center_offset_x"] > 0.02:
            errors.append(f"{filename}: nine-slice surface is horizontally asymmetric and may be clipped")
        if nine_slice_surface and metrics["horizontal_alpha_asymmetry"] > 0.04:
            errors.append(f"{filename}: nine-slice cap profiles are asymmetric and may be clipped")
        if not expects_transparency:
            continue
        if metrics["transparent_ratio"] < 0.05:
            errors.append(f"{filename}: transparent background is missing")
        minimum_subject_ratio = 0.15 if asset_id.startswith("fx_") else 0.35
        maximum_center_offset = 0.20 if asset_id.startswith(("item_", "fx_")) else 0.15
        if (not allow_sparse_canvas
                and (metrics["visible_ratio"] < (0.02 if asset_id.startswith("fx_") else 0.08)
                or metrics["bounds_width_ratio"] < minimum_subject_ratio
                or metrics["bounds_height_ratio"] < minimum_subject_ratio)):
            errors.append(f"{filename}: visible subject is too small for the canvas")
        if (not allow_sparse_canvas and (metrics["center_offset_x"] > maximum_center_offset
                or metrics["center_offset_y"] > maximum_center_offset)):
            errors.append(f"{filename}: visible subject is not centered")
        min_x, min_y, max_x, max_y = metrics["bounds"]
        safe_x = min(4, max(1, round(metrics["width"] * 0.02)))
        safe_y = min(4, max(1, round(metrics["height"] * 0.02)))
        if (min_x < safe_x or min_y < safe_y
                or max_x >= metrics["width"] - safe_x or max_y >= metrics["height"] - safe_y):
            errors.append(f"{filename}: visible subject touches the canvas edge and may be clipped")
    return errors


def cached_required_asset_visual_errors(manifest, folder):
    """Cache expensive pixel validation until either the contract or a file changes."""
    folder = Path(folder)
    entries = []
    for item in manifest.get("assets", []):
        if (not isinstance(item, dict) or item.get("delivery") != "file"
                or not item.get("required", True)):
            continue
        filename = str(item.get("filename", ""))
        path = folder / filename
        try:
            stat = path.stat()
        except OSError:
            continue
        entries.append({
            "filename": filename,
            "size": stat.st_size,
            "mtimeNs": stat.st_mtime_ns,
            "renderMode": item.get("renderMode"),
            "alphaMode": item.get("alphaMode"),
            "allowSparseCanvas": item.get("allowSparseCanvas", False),
            "notes": item.get("notes", ""),
        })
    signature = hashlib.sha256(json.dumps(
        entries, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    cache_path = folder / ".studio-visual-validation.json"
    cached = read_json(cache_path)
    if (isinstance(cached, dict) and cached.get("signature") == signature
            and isinstance(cached.get("errors"), list)):
        return [str(error) for error in cached["errors"]]
    errors = required_asset_visual_errors(manifest, folder)
    write_json(cache_path, {"schema": 1, "signature": signature, "errors": errors})
    return errors


def generate_asset_overview(row, version, source_overrides=None):
    """Render a website-ready contact sheet without mixing it into runtime art assets."""
    root = Path(row["root"])
    production = root / "03_assets" / version / "production"
    showcase = root / "03_assets" / version / "showcase"
    overrides = source_overrides or {}
    manifest = read_json(production / "required-assets.json") or {}
    contracted_files = {
        str(item.get("filename", "")).replace("\\", "/")
        for item in manifest.get("assets", [])
        if isinstance(item, dict) and item.get("delivery") == "file"
    }
    assets = []
    if production.is_dir():
        for path in sorted(production.rglob("*")):
            if (not path.is_file() or path.suffix.lower() not in DEVELOPMENT_ART_SUFFIXES
                    or path.name.startswith("_") or "preview" in path.stem.lower()):
                continue
            if contracted_files and path.relative_to(production).as_posix() not in contracted_files:
                continue
            source = Path(overrides.get(path.stem, path))
            if not source.is_file():
                continue
            mime = {
                ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".webp": "image/webp", ".gif": "image/gif",
            }[source.suffix.lower()]
            dimensions = png_dimensions(source) if source.suffix.lower() == ".png" else None
            assets.append({
                "id": path.stem,
                "file": path.relative_to(production).as_posix(),
                "source": source,
                "bytes": source.stat().st_size,
                "dimensions": list(dimensions) if dimensions else None,
                "dataUrl": f"data:{mime};base64,{base64.b64encode(source.read_bytes()).decode('ascii')}",
            })
    if not assets:
        raise RuntimeError("无法生成素材总览图：正式素材目录中没有图片。")

    columns = 5
    rows = (len(assets) + columns - 1) // columns
    width = 1600
    height = 190 + rows * 300 + 90
    cards = []
    for asset in assets:
        size = (f"{asset['dimensions'][0]} × {asset['dimensions'][1]}"
                if asset["dimensions"] else f"{max(1, round(asset['bytes'] / 1024))} KB")
        cards.append(
            '<article class="asset"><div class="image"><img src="' + asset["dataUrl"]
            + '" alt=""></div><strong>' + html.escape(asset["id"])
            + '</strong><span>' + html.escape(size) + '</span></article>'
        )
    title = html.escape(str(row["title"]))
    document = f"""<!doctype html><html><head><meta charset="utf-8"><style>
*{{box-sizing:border-box}}html,body{{margin:0;width:{width}px;min-height:{height}px}}
body{{padding:54px 60px 44px;font-family:'Microsoft YaHei','Segoe UI',sans-serif;color:#20223e;
background:radial-gradient(circle at 85% 0,#8373db55,transparent 34%),linear-gradient(145deg,#f7f5ff,#eef1f8)}}
header{{height:104px;display:flex;align-items:flex-start;justify-content:space-between}}
h1{{margin:0 0 10px;font-size:42px;line-height:1.1}}header p{{margin:0;color:#666b84;font-size:20px}}
.badge{{padding:12px 18px;border:1px solid #ffffffaa;border-radius:999px;background:#ffffff99;color:#5a4eb0;font-weight:700}}
main{{display:grid;grid-template-columns:repeat({columns},1fr);gap:20px}}
.asset{{height:280px;padding:14px;border:1px solid #dfe2ec;border-radius:20px;background:#ffffffdd;box-shadow:0 12px 30px #30355314}}
.image{{height:210px;display:grid;place-items:center;overflow:hidden;border-radius:14px;
background-color:#f6f7fb;background-image:linear-gradient(45deg,#e3e5ed 25%,transparent 25%),linear-gradient(-45deg,#e3e5ed 25%,transparent 25%),linear-gradient(45deg,transparent 75%,#e3e5ed 75%),linear-gradient(-45deg,transparent 75%,#e3e5ed 75%);background-size:20px 20px;background-position:0 0,0 10px,10px -10px,-10px 0}}
.image img{{max-width:92%;max-height:92%;object-fit:contain;filter:drop-shadow(0 7px 7px #3335)}}
.asset strong{{display:block;margin-top:11px;font-size:16px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.asset span{{display:block;margin-top:4px;color:#777b91;font-size:13px}}
footer{{height:70px;display:flex;align-items:flex-end;justify-content:space-between;color:#777b91;font-size:14px}}
</style></head><body><header><div><h1>{title}</h1><p>游戏美术素材总览 · {html.escape(version)}</p></div><div class="badge">{len(assets)} 项独立素材</div></header>
<main>{''.join(cards)}</main><footer><span>透明 PNG 以棋盘格展示</span><span>由造趣工作台自动生成</span></footer></body></html>"""

    showcase.mkdir(parents=True, exist_ok=True)
    target = showcase / "asset-overview.png"
    temporary = showcase / ".asset-overview.tmp.png"
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": width, "height": height}, device_scale_factor=1)
            page.set_content(document, wait_until="load")
            page.screenshot(path=str(temporary), full_page=True)
        finally:
            browser.close()
    temporary.replace(target)
    metadata = {
        "schema": 1, "version": version, "title": str(row["title"]),
        "createdAt": now_iso(), "file": target.relative_to(root).as_posix(),
        "width": width, "height": height, "assetCount": len(assets),
        "assets": [{key: value for key, value in asset.items() if key not in ("source", "dataUrl")}
                   for asset in assets],
    }
    write_json(showcase / "asset-overview.json", metadata)
    return metadata


def _resize_nine_slice(source, target_size, insets):
    """Resize a contracted nine-slice image while preserving its four corners."""
    source = source.convert("RGBA")
    source_width, source_height = source.size
    left, right = insets["left"], insets["right"]
    top, bottom = insets["top"], insets["bottom"]
    target_width, target_height = target_size
    if left + right >= source_width or top + bottom >= source_height:
        raise ValueError("nine-slice insets leave no stretchable center")
    if target_width <= left + right or target_height <= top + bottom:
        raise ValueError("nine-slice target is smaller than its protected borders")

    source_x = (0, left, source_width - right, source_width)
    source_y = (0, top, source_height - bottom, source_height)
    target_x = (0, left, target_width - right, target_width)
    target_y = (0, top, target_height - bottom, target_height)
    output = Image.new("RGBA", target_size, (0, 0, 0, 0))
    for row_index in range(3):
        for column_index in range(3):
            source_box = (
                source_x[column_index], source_y[row_index],
                source_x[column_index + 1], source_y[row_index + 1],
            )
            target_box = (
                target_x[column_index], target_y[row_index],
                target_x[column_index + 1], target_y[row_index + 1],
            )
            patch = source.crop(source_box)
            patch_size = (target_box[2] - target_box[0], target_box[3] - target_box[1])
            if patch.size != patch_size:
                patch = patch.resize(patch_size, Image.Resampling.LANCZOS)
            output.alpha_composite(patch, (target_box[0], target_box[1]))
    return output


def generate_nine_slice_preview(row, version):
    """Generate durable two-size evidence for every approved nine-slice asset."""
    root = Path(row["root"])
    production = root / "03_assets" / version / "production"
    showcase = root / "03_assets" / version / "showcase"
    manifest = read_json(production / "required-assets.json") or {}
    assets = [
        item for item in manifest.get("assets", [])
        if isinstance(item, dict) and item.get("delivery") == "file"
        and item.get("renderMode") == "nine-slice"
    ]
    target = showcase / "nine-slice-preview.png"
    metadata_path = showcase / "nine-slice-preview.json"
    if not assets:
        target.unlink(missing_ok=True)
        metadata_path.unlink(missing_ok=True)
        return {"schema": 1, "version": version, "assetCount": 0, "assets": []}

    cell_width = 440
    header_height = 104
    row_height = 250
    canvas = Image.new("RGBA", (cell_width * 3, header_height + row_height * len(assets)), "#f1f3f8")
    draw = ImageDraw.Draw(canvas)
    try:
        title_font = ImageFont.truetype("arialbd.ttf", 28)
        label_font = ImageFont.truetype("arial.ttf", 18)
        small_font = ImageFont.truetype("arial.ttf", 14)
    except OSError:
        title_font = label_font = small_font = ImageFont.load_default()
    draw.text((28, 22), f"Nine-slice stretch validation - {version}", fill="#20223e", font=title_font)
    draw.text((28, 62), "SOURCE / WIDE / TALL - corners preserved, center stretched", fill="#666b84", font=label_font)

    evidence = []
    checker = ((232, 234, 241, 255), (250, 250, 253, 255))

    def draw_checker(box):
        x0, y0, x1, y1 = box
        size = 14
        for y in range(y0, y1, size):
            for x in range(x0, x1, size):
                color = checker[((x - x0) // size + (y - y0) // size) % 2]
                draw.rectangle((x, y, min(x + size, x1), min(y + size, y1)), fill=color)

    for index, item in enumerate(assets):
        filename = str(item.get("filename", ""))
        source_path = production / filename
        if not source_path.is_file():
            raise RuntimeError(f"nine-slice source is missing: {filename}")
        insets = item.get("nineSlice") or {}
        if not valid_nine_slice_insets(insets):
            raise RuntimeError(f"nine-slice insets are invalid: {filename}")
        with Image.open(source_path) as opened:
            source = opened.convert("RGBA")
        source_width, source_height = source.size
        minimum_width = insets["left"] + insets["right"] + 1
        minimum_height = insets["top"] + insets["bottom"] + 1
        wide_size = (max(minimum_width, round(source_width * 1.65)), max(minimum_height, source_height))
        tall_size = (max(minimum_width, source_width), max(minimum_height, round(source_height * 1.55)))
        renders = [source, _resize_nine_slice(source, wide_size, insets), _resize_nine_slice(source, tall_size, insets)]
        labels = [f"SOURCE {source_width}x{source_height}", f"WIDE {wide_size[0]}x{wide_size[1]}", f"TALL {tall_size[0]}x{tall_size[1]}"]
        row_top = header_height + index * row_height
        draw.rectangle((12, row_top + 8, canvas.width - 12, row_top + row_height - 8), fill="#ffffff", outline="#dadde8", width=2)
        draw.text((28, row_top + 18), str(item.get("id") or Path(filename).stem), fill="#20223e", font=label_font)
        draw.text((300, row_top + 20), f"L{insets['left']} R{insets['right']} T{insets['top']} B{insets['bottom']}", fill="#666b84", font=small_font)
        for column, (render, label) in enumerate(zip(renders, labels)):
            box = (column * cell_width + 28, row_top + 54, (column + 1) * cell_width - 28, row_top + 210)
            draw_checker(box)
            available = (box[2] - box[0] - 20, box[3] - box[1] - 20)
            scale = min(available[0] / render.width, available[1] / render.height, 1.0)
            display_size = (max(1, round(render.width * scale)), max(1, round(render.height * scale)))
            display = render if display_size == render.size else render.resize(display_size, Image.Resampling.LANCZOS)
            x = box[0] + (box[2] - box[0] - display.width) // 2
            y = box[1] + (box[3] - box[1] - display.height) // 2
            canvas.alpha_composite(display, (x, y))
            draw.text((box[0], row_top + 218), label, fill="#4f536c", font=small_font)
        evidence.append({
            "id": item.get("id"), "filename": filename,
            "sourceSize": [source_width, source_height],
            "wideSize": list(wide_size), "tallSize": list(tall_size),
            "nineSlice": dict(insets),
        })

    showcase.mkdir(parents=True, exist_ok=True)
    temporary = showcase / ".nine-slice-preview.tmp.png"
    canvas.convert("RGB").save(temporary, "PNG", optimize=True)
    temporary.replace(target)
    metadata = {
        "schema": 1, "version": version, "createdAt": now_iso(),
        "file": target.relative_to(root).as_posix(),
        "assetCount": len(evidence), "assets": evidence,
    }
    write_json(metadata_path, metadata)
    return metadata


def asset_note_dimensions(item):
    # Sizes appended by the render reviewer describe on-screen usage.
    notes = str(item.get("notes", "")).split("\u4e5d\u5bab\u683c\u5ba1\u67e5\uff1a", 1)[0]
    return list(dict.fromkeys(
        (int(match[1]), int(match[2]))
        for match in re.finditer(r"(?<!\d)(\d{2,5})\s*[xX\u00d7]\s*(\d{2,5})(?!\d)", notes)
    ))


def valid_art_source_dimensions(item, dimensions, folder):
    filename = item.get("filename")
    if (item.get("delivery") != "file" or item.get("dimensions") is not None
            or not isinstance(filename, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*\.png", filename)
            or not isinstance(dimensions, list) or len(dimensions) != 2
            or not all(type(value) is int and value > 0 for value in dimensions)):
        return False
    size = tuple(dimensions)
    note_sizes = asset_note_dimensions(item)
    return (len(note_sizes) != 1 or size == note_sizes[0]) and png_dimensions(folder / filename) == size


def apply_art_source_dimensions(manifest, delivery, folder):
    if not isinstance(delivery, dict) or not isinstance(delivery.get("assets"), list):
        return manifest
    declared_sizes = {}
    for item in delivery["assets"]:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            key = (item["id"], item.get("filename"))
            if isinstance(key[1], str):
                declared_sizes[key] = item.get("dimensions")
    assets = []
    for item in manifest.get("assets", []):
        if isinstance(item, dict) and item.get("delivery") == "file":
            dimensions = declared_sizes.get((str(item.get("id")), str(item.get("filename"))))
            if valid_art_source_dimensions(item, dimensions, folder):
                item = {**item, "dimensions": dimensions}
        assets.append(item)
    return {**manifest, "assets": assets}


def required_asset_file_errors(manifest, folder):
    """Validate machine-readable size requirements embedded in asset notes."""
    errors = []
    for item in manifest.get("assets", []):
        if (not isinstance(item, dict) or item.get("delivery") != "file"
                or not item.get("required", True)):
            continue
        filename = item.get("filename", "")
        path = folder / filename
        if not path.is_file():
            continue
        actual = png_dimensions(path)
        if item.get("renderMode") == "nine-slice":
            insets = item.get("nineSlice") or {}
            if not valid_nine_slice_insets(insets):
                errors.append(f"{filename} 缺少有效的九宫格四边保护区")
            elif actual:
                if insets["left"] + insets["right"] >= actual[0]:
                    errors.append(f"{filename} 左右保护区没有留下可拉伸中心")
                if insets["top"] + insets["bottom"] >= actual[1]:
                    errors.append(f"{filename} 上下保护区没有留下可拉伸中心")
        dimensions = item.get("dimensions")
        if (isinstance(dimensions, list) and len(dimensions) == 2
                and all(isinstance(value, int) and value > 0 for value in dimensions)):
            expected = tuple(dimensions)
            if actual is None:
                errors.append(
                    f"{filename} is not a valid PNG; contract requires {expected[0]}x{expected[1]}"
                )
            elif actual != expected:
                errors.append(
                    f"{filename} size is {actual[0]}x{actual[1]}; contract requires {expected[0]}x{expected[1]}"
                )
            continue
        expected_sizes = asset_note_dimensions(item)
        if not expected_sizes:
            continue
        # Legacy prose sometimes contains both the source-page size and the
        # actual extracted asset size. An explicit dimensions field remains
        # authoritative; without it, accept an actual PNG that matches any
        # documented size instead of blindly treating the first pair as the
        # source contract.
        if actual in expected_sizes:
            continue
        expected = expected_sizes[0]
        if actual is None:
            errors.append(f"{filename} 不是有效的 PNG，合同要求 {expected[0]}x{expected[1]}")
        elif len(expected_sizes) > 1:
            choices = "、".join(f"{width}x{height}" for width, height in expected_sizes)
            errors.append(
                f"{filename} 尺寸为 {actual[0]}x{actual[1]}，说明包含多个尺寸 {choices}；"
                "请使用 dimensions 明确唯一素材尺寸"
            )
        elif actual != expected:
            errors.append(
                f"{filename} 尺寸为 {actual[0]}x{actual[1]}，合同要求 {expected[0]}x{expected[1]}"
            )
    return errors


def attempt_summary(row, number):
    version_row = {**dict(row), "attempt": number}
    run, engine, build, qa = folders(version_row)
    files = [name for folder, names in ((run, RUN_ARTIFACTS), (qa, QA_ARTIFACTS))
             for name in names if (folder / name).is_file()]
    run_record = read_json(run / "run.json")
    review = read_json(qa / "review.json")
    failure = read_json(run / "failure.json")
    if failure:
        display_status, display_label = "failed", "执行失败"
    elif review and review.get("result") == "通过":
        display_status, display_label = "passed", "已通过"
    elif review and review.get("result") == "返工":
        display_status, display_label = "returned", "已退回"
    elif number < row["attempt"] and run_record and run_record.get("status") in ("running", "scheduled"):
        display_status, display_label = "superseded", "已中断 · 后续版本已创建"
    elif number == row["attempt"] and row["status"] == "blocked":
        display_status, display_label = "failed", "待处理"
    elif number == row["attempt"] and row["status"] in ("production_queued", "art_design", "asset_qa", "motion_design", "audio_design", "production_review"):
        display_status = "running" if row["status"] in ("art_design", "motion_design", "audio_design") else "waiting"
        display_label = {
            "production_queued": "素材制作已排队", "art_design": "美术制作中", "asset_qa": "UI 素材 QA 中",
            "motion_design": "动画制作中", "audio_design": "音效设计中", "production_review": "待确认素材",
        }[row["status"]]
    elif number == row["attempt"] and row["status"].startswith("main_review_"):
        display_status, display_label = "running", "主 Agent 验收中"
    elif number == row["attempt"] and row["status"] in ("product_draft", "product_review"):
        display_status, display_label = "waiting", (
            "等待玩法沟通或导入 PRD" if row["status"] == "product_draft" else "待确认 PRD"
        )
    elif number == row["attempt"] and row["status"] in ("ui_queued", "ui_design", "ui_reference_review", "ui_pages_queued", "ui_pages_design", "ui_review"):
        display_status = "running" if row["status"] in ("ui_design", "ui_pages_design") else "waiting"
        display_label = {
            "ui_queued": "UI 参考图已排队", "ui_design": "UI 参考图设计中",
            "ui_reference_review": "待确认 UI 参考图", "ui_pages_queued": "完整 UI 已排队",
            "ui_pages_design": "完整 UI 设计中", "ui_review": "待确认完整 UI",
        }[row["status"]]
    elif number == row["attempt"] and row["status"] in ("queued", "develop", "build", "test"):
        display_status, display_label = "running", "正在执行"
    elif number == row["attempt"] and row["status"] == "review":
        display_status, display_label = "waiting", "待你试玩"
    elif number == row["attempt"] and row["status"] == "done":
        display_status, display_label = "passed", "已通过"
    else:
        display_status = (run_record or {}).get("status", "unknown")
        display_label = {"passed": "已完成", "failed": "执行失败", "awaiting_user": "待确认"}.get(display_status, "记录不完整")
    return {
        "attempt": number,
        "build": f"build-{number:03d}",
        "cocosProject": str(engine),
        "files": files,
        "playable": (build / "game" / "index.html").is_file(),
        "run": run_record,
        "review": review,
        "failure": failure,
        "deletable": number < row["attempt"] and bool(failure),
        "displayStatus": display_status,
        "displayLabel": display_label,
    }


def failed_attempt_storage_paths(row, number):
    root = Path(row["root"]).resolve()
    build = f"build-{number:03d}"
    candidates = (
        root / "10_runs" / "development" / build,
        root / "07_builds" / build,
        root / "08_qa" / build,
        root / "06_cocos" / "game" / "build" / build,
        root / "06_cocos" / "game" / "build-validation" / build,
    )
    resolved = []
    for candidate in candidates:
        target = candidate.resolve()
        if root not in target.parents or target.name != build:
            raise ValueError("构建清理路径不安全，已停止删除。")
        resolved.append(target)
    return resolved


def deleted_attempt_numbers(row):
    data = read_json(Path(row["root"]) / "10_runs" / "deleted-attempts.json") or {}
    values = data.get("attempts", []) if isinstance(data, dict) else []
    return {value for value in values if isinstance(value, int) and value > 0}


def development_attempt_numbers(row):
    deleted = deleted_attempt_numbers(row)
    return [number for number in range(1, row["attempt"] + 1) if number not in deleted]


def delete_failed_attempt(row, number):
    if number < 1 or number >= row["attempt"]:
        raise ValueError("只能删除已经被后续版本取代的历史构建。")
    version_row = {**dict(row), "attempt": number}
    run, _, _, _ = folders(version_row)
    if not (run / "failure.json").is_file():
        raise ValueError("只能删除明确执行失败的历史构建。")
    removed_bytes = 0
    removed_paths = []
    for target in failed_attempt_storage_paths(row, number):
        if not target.is_dir():
            continue
        removed_bytes += sum(path.stat().st_size for path in target.rglob("*") if path.is_file())
        shutil.rmtree(target)
        removed_paths.append(target)
    marker = Path(row["root"]) / "10_runs" / "deleted-attempts.json"
    deleted = deleted_attempt_numbers(row)
    deleted.add(number)
    write_json(marker, {
        "schema": 1,
        "attempts": sorted(deleted),
        "updatedAt": now_iso(),
    })
    return {"bytes": removed_bytes, "paths": removed_paths}


def historical_package_paths(row):
    if row["status"] in STOPPABLE_TASK_STATUSES:
        raise ValueError("请等当前制作任务结束后再清理构建包。")
    root = Path(row["root"]).resolve()
    _, workspace, _, _ = folders({**dict(row), "root": str(root)})
    builds = root / "07_builds"
    reports = root / "08_qa"
    protected = {f"build-{row['attempt']:03d}", project_profile(row).get("formalProductionBase")}
    project = read_json(root / "project.json") or {}
    protected.add(project.get("approved_build"))
    playable = [
        path.name for path in builds.glob("build-*")
        if re.fullmatch(r"build-\d{3,}", path.name)
        and int(path.name.removeprefix("build-")) < row["attempt"]
        and (path / "web/game/index.html").is_file()
    ]
    if playable:
        protected.add(max(playable, key=lambda name: int(name.removeprefix("build-"))))

    def can_clean(build):
        return (build not in protected and int(build.removeprefix("build-")) < row["attempt"]
                and not (root / "10_runs/development" / build / "graybox-approval.json").is_file()
                and (read_json(reports / build / "01/review.json") or {}).get("result") != "通过")

    def is_web_package(folder):
        return (folder / "index.html").is_file() and (folder / "src/settings.json").is_file()

    def is_browser_profile(folder):
        return (folder / "Local State").is_file() and (folder / "Default").is_dir()

    candidates = []
    for entry in builds.glob("build-*"):
        if re.fullmatch(r"build-\d{3,}", entry.name) and can_clean(entry.name):
            candidates.append(entry / "web")
    for base in (workspace / "build", workspace / "build-validation", workspace / "temp"):
        for entry in base.iterdir() if base.is_dir() else ():
            build = re.search(r"(?<!\w)build-\d{3,}(?!\d)", entry.name)
            if build:
                if not can_clean(build[0]) or not entry.is_dir():
                    continue
                if is_browser_profile(entry) or is_web_package(entry):
                    candidates.append(entry)
                else:
                    for child in entry.iterdir():
                        if is_browser_profile(child) or is_web_package(child):
                            candidates.append(child)
                        for name in ("game", "web-mobile"):
                            if is_web_package(child / name):
                                candidates.append(child / name)
            elif entry.name.startswith(("edge-", "chromium-")) and is_browser_profile(entry):
                candidates.append(entry)
    return sorted({
        path.relative_to(root).as_posix() for path in candidates
        if path.is_dir() and not path.is_symlink() and path.resolve() == path and root in path.parents
    })


def active_task_payload(row, history, attempt):
    status = row["status"]
    previous = next((event["status"] for event in reversed(history[:-1]) if event["status"] != "blocked"), None)
    effective = previous if status == "blocked" and previous else status
    level_task = effective in ("level_queued", "level_design", "main_review_level")
    ui_task = effective in ("ui_queued", "ui_design", "ui_reference_review", "ui_pages_queued", "ui_pages_design", "main_review_ui", "ui_review")
    production_task = effective in ("production_queued", "art_design", "asset_qa", "main_review_art", "motion_design", "main_review_motion", "audio_design", "main_review_audio", "asset_repair_queued", "asset_repair", "production_review")
    state = {
        "product_draft": "waiting", "product_review": "waiting",
        "level_queued": "queued", "ui_queued": "queued", "ui_pages_queued": "queued", "queued": "queued",
        "production_queued": "queued", "asset_repair_queued": "queued", "asset_repair": "active",
        "art_design": "running", "asset_qa": "running", "motion_design": "running", "audio_design": "running", "level_design": "running",
        "main_review_level": "running", "main_review_ui": "running", "main_review_art": "running", "main_review_motion": "running", "main_review_audio": "running",
        "main_review_develop": "running", "main_review_qa": "running",
        "ui_design": "running", "ui_pages_design": "running", "develop": "running", "build": "running", "test": "running",
        "ui_reference_review": "waiting", "ui_review": "waiting", "production_review": "waiting",
        "review": "waiting", "done": "passed", "blocked": "failed",
    }.get(status, "unknown")
    labels = {
        "product_draft": "等待玩法沟通或导入 PRD", "product_review": "PRD 草稿等待确认",
        "level_queued": "关卡策划已排队", "level_design": "关卡策划 Agent 正在设计", "main_review_level": "主 Agent 正在验收关卡方案",
        "ui_queued": "UI 参考图已排队", "ui_design": "UI 参考图正在设计", "ui_reference_review": "UI 参考图等待确认",
        "ui_pages_queued": "完整 UI 页面已排队", "ui_pages_design": "正在扩展完整 UI 页面", "ui_review": "完整 UI 页面等待确认",
        "production_queued": "素材制作任务已排队", "art_design": "美术 Agent 正在制作素材", "asset_qa": "UI 素材 QA 正在重拼五张页面",
        "asset_repair_queued": "单素材返修已排队", "asset_repair": "美术 Agent 正在返修所选素材",
        "motion_design": "动画 Agent 正在制作动画", "audio_design": "音效设计 Agent 正在制作音效方案", "production_review": "素材、动画与音效等待确认",
        "main_review_ui": "主 Agent 正在验收 UI", "main_review_art": "主 Agent 正在验收美术交付",
        "main_review_motion": "主 Agent 正在验收动画交付", "main_review_audio": "主 Agent 正在验收音效交付",
        "main_review_develop": "主 Agent 正在验收开发交付", "main_review_qa": "主 Agent 正在复核验收证据",
        "queued": "开发任务已排队", "develop": "开发 Agent 正在执行", "build": "Cocos 正在构建",
        "test": "QA Agent 正在检查", "review": "构建等待最终试玩", "done": "项目已通过",
        "blocked": "任务已停止，等待处理",
    }
    next_actions = {
        "product_draft": "请在玩法提案中描述要做的游戏，或导入外部 PRD。",
        "product_review": "可继续沟通修改；确认 PRD 后会先进入关卡策划。",
        "level_queued": "无需操作，等待关卡策划 Agent 开始。", "level_design": "无需操作，等待关卡目标、参数与验收条件完成。",
        "main_review_level": "无需操作，等待主 Agent 完成关卡方案验收。",
        "ui_queued": "无需操作，等待 UI Agent 开始参考图设计。", "ui_design": "无需操作，等待首张 UI 参考图完成。",
        "ui_reference_review": "请确认参考图的画风、地图视角和玩法布局，再继续设计其他页面。",
        "ui_pages_queued": "无需操作，等待 UI Agent 扩展其他页面。", "ui_pages_design": "无需操作，等待游戏首页、选关页、游戏页和胜负页面完成。",
        "ui_review": "请查看 UI 预览和素材交付，通过或填写修改意见。",
        "production_queued": "无需操作，等待美术 Agent 开始。",
        "asset_repair_queued": "无需操作，等待所选素材开始返修。",
        "asset_repair": "无需操作，原图、意见和参考图正在用于生成修复版本。",
        "art_design": "无需操作，等待美术素材制作完成。",
        "asset_qa": "无需操作，QA 正在检查独立素材、参考图一致性和九宫格拉伸。",
        "motion_design": "无需操作，等待动画需求检查和制作完成。", "audio_design": "无需操作，等待音效事件与混音规则完成。",
        "production_review": "请检查美术、动画与音效交付，通过后才会进入开发。",
        "main_review_ui": "无需操作，等待主 Agent 完成 UI 验收。",
        "main_review_art": "无需操作，等待主 Agent 完成美术验收。",
        "main_review_motion": "无需操作，等待主 Agent 完成动画验收。", "main_review_audio": "无需操作，等待主 Agent 完成音效验收。",
        "main_review_develop": "无需操作，等待主 Agent 检查工程交付。",
        "main_review_qa": "无需操作，等待主 Agent 复核构建证据。",
        "queued": "无需操作，等待开发 Agent 开始。", "develop": "无需操作，可稍后查看 Codex 日志。",
        "build": "无需操作，等待 Cocos 构建完成。", "test": "无需操作，等待启动检查完成。",
        "review": "请打开试玩，通过或填写返工意见。", "done": "无需操作，可进入运营交付。",
        "blocked": "请查看失败摘要和建议动作，再选择 UI 设计或重新安排。",
    }
    role = {
        "product_draft": "主 Agent", "product_review": "你",
        "level_queued": "主 Agent", "level_design": "关卡策划 Agent", "main_review_level": "主 Agent",
        "ui_queued": "主 Agent", "ui_design": "UI 设计 Agent", "ui_reference_review": "你",
        "ui_pages_queued": "主 Agent", "ui_pages_design": "UI 设计 Agent", "ui_review": "你",
        "production_queued": "主 Agent", "art_design": "美术 Agent", "asset_qa": "UI 素材 QA Agent",
        "asset_repair_queued": "主 Agent", "asset_repair": "美术 Agent",
        "motion_design": "动画 Agent", "audio_design": "音效设计 Agent", "production_review": "你",
        "main_review_ui": "主 Agent", "main_review_art": "主 Agent",
        "main_review_motion": "主 Agent", "main_review_audio": "主 Agent", "main_review_develop": "主 Agent", "main_review_qa": "主 Agent",
        "queued": "主 Agent", "develop": "开发 Agent", "build": "开发 Agent",
        "test": "QA Agent", "review": "你", "done": "你",
    }.get(effective, "主 Agent")
    task_id = (
        f"{row['id']}:ui:{current_ui_version(row) or next_ui_version(Path(row['root']))}"
        if ui_task else (attempt.get("run") or {}).get("task_id", f"{row['id']}:development:build-{row['attempt']:03d}")
    )
    product_task = effective in ("product_draft", "product_review")
    if product_task:
        task_id = f"{row['id']}:product:{latest_prd_version(row) or 'draft'}"
    if level_task:
        task_id = f"{row['id']}:level:{current_prd_version(row) or latest_prd_version(row) or 'draft'}"
    if production_task:
        task_id = f"{row['id']}:production:{approved_ui_version(row) or current_ui_version(row) or 'pending'}"
    updated = history[-1]["time"] if history else None
    next_action = next_actions.get(status, "请刷新后查看。")
    failure_stage = (attempt.get("failure") or {}).get("stage")
    if status == "blocked" and level_task:
        next_action = "请在关卡策划节点点击“重新安排关卡策划”。关卡方案通过前不会启动 UI、素材或开发。"
    elif status == "blocked" and failure_stage == "develop":
        next_action = "请在开发构建节点点击“重新安排开发”。已完成的 UI、素材和动画不会重做。"
    return {
        "taskId": task_id, "type": "玩法提案" if product_task else "关卡策划" if level_task else "UI 设计" if ui_task else "素材制作" if production_task else "游戏开发", "role": role,
        "state": state, "stateLabel": labels.get(status, status), "status": status,
        "message": row["note"], "nextAction": next_action,
        "updatedAt": updated, "isRunning": state == "running",
    }


def production_activity(row, history):
    version = approved_ui_version(row)
    if not version:
        return None
    run = production_run_path(row, version)
    status = row["status"]
    failure = read_json(run / "failure.json") or {}
    failed_stage = failure.get("stage") if status == "blocked" else None

    def step(key, label, active_status, output):
        if output.is_file():
            state = "done"
        elif failed_stage == active_status:
            state = "failed"
        elif status == active_status:
            state = "active"
        else:
            state = "waiting"
        return {"key": key, "label": label, "state": state}

    steps = [
        step("art", "美术素材", "art_design", Path(row["root"]) / "03_assets" / version / "production" / "art-report.md"),
        step("asset_qa", "UI 素材 QA", "asset_qa", Path(row["root"]) / "03_assets" / version / "qa" / "ui-asset-qa.json"),
        step("motion", "动画制作", "motion_design", Path(row["root"]) / "04_motion" / version / "motion-report.md"),
        step("audio", "音效设计", "audio_design", Path(row["root"]) / "05_audio" / version / "audio-report.md"),
    ]
    active_status = status if status in ("art_design", "asset_qa", "motion_design", "audio_design") else None
    started = next((event["time"] for event in reversed(history) if event["status"] == active_status), None)
    log = run / ("art.log" if status == "art_design" else "ui-asset-qa.log" if status == "asset_qa"
                 else "audio.log" if status == "audio_design" else "motion.log")
    log_time = log.stat().st_mtime if active_status and log.is_file() else None
    last_activity = max(value for value in (started, log_time) if value is not None) if (started or log_time) else None
    now = time.time()
    idle = max(0, int(now - last_activity)) if last_activity else None
    elapsed = max(0, int(now - started)) if started else None
    return {
        "version": version, "steps": steps, "activeStage": active_status,
        "startedAt": started, "lastActivityAt": last_activity,
        "elapsedSeconds": elapsed, "idleSeconds": idle,
        "logBytes": log.stat().st_size if active_status and log.is_file() else 0,
        "quiet": bool(active_status and idle is not None and idle >= 600),
        "failed": bool(failed_stage), "failureStage": failed_stage,
        "stopped": bool(failed_stage and failure.get("type") == "TaskCancelled"),
        "failureMessage": str(failure.get("message", "")) if failed_stage else "",
    }


def production_render_contract_status(row, version):
    """Expose nine-slice review separately from later artwork validation.

    A production run can successfully finish the render-contract review and then
    fail while validating generated PNG files.  Keeping these states separate
    prevents the UI from describing a completed review as missing.
    """
    if not version:
        return None
    root = Path(row["root"])
    production = root / "03_assets" / str(version) / "production"
    run = production_run_path(row, str(version))
    analysis = read_json(production / "nine-slice-analysis.json")
    if not isinstance(analysis, dict):
        analysis = read_json(run / "nine-slice-analysis.json")
    if not isinstance(analysis, dict):
        analysis = read_json(run / "workspace" / "contract-review-output" / "nine-slice-analysis.json")
    decisions = analysis.get("decisions", []) if isinstance(analysis, dict) else []
    decisions = [item for item in decisions if isinstance(item, dict)]
    reviewed_pages = analysis.get("reviewedPages", []) if isinstance(analysis, dict) else []
    nine_slice = [item for item in decisions if item.get("renderMode") == "nine-slice"]
    sprite = [item for item in decisions if item.get("renderMode") == "sprite"]

    manifest = read_json(production / "required-assets.json")
    if not isinstance(manifest, dict):
        manifest = read_json(run / "workspace" / "contract-review-output" / "required-assets.json")
    dimension_issues = []
    for item in (manifest or {}).get("assets", []):
        if (not isinstance(item, dict) or item.get("delivery") != "file"
                or not item.get("required", True)):
            continue
        dimensions = item.get("dimensions")
        if (not isinstance(dimensions, list) or len(dimensions) != 2
                or not all(isinstance(value, int) and value > 0 for value in dimensions)):
            continue
        filename = str(item.get("filename", ""))
        path = production / filename
        if not path.is_file():
            continue
        actual = png_dimensions(path)
        expected = tuple(dimensions)
        if actual and actual != expected:
            dimension_issues.append({
                "assetId": str(item.get("id", filename)), "filename": filename,
                "actual": list(actual), "expected": list(expected),
            })

    summary_exists = (run / "production-summary.json").is_file()
    analysis_complete = bool(decisions and len(reviewed_pages) >= 5)
    production_failure = read_json(run / "failure.json") or {}
    downstream_failed = bool(row["status"] == "blocked" and analysis_complete and production_failure.get("stage"))
    state = "completed" if summary_exists and not downstream_failed else "analyzed" if analysis_complete else "pending"
    return {
        "state": state,
        "analysisComplete": analysis_complete,
        "reviewedPageCount": len(reviewed_pages),
        "reviewedPages": reviewed_pages,
        "targetCount": len(decisions),
        "nineSliceCount": len(nine_slice),
        "spriteCount": len(sprite),
        "nineSliceAssets": [{
            "assetId": str(item.get("assetId", "")),
            "nineSlice": item.get("nineSlice"),
            "reason": str(item.get("reason", "")),
        } for item in nine_slice],
        "dimensionIssues": dimension_issues,
        "downstreamFailed": downstream_failed,
    }


def has_files(path):
    return path.is_dir() and any(item.is_file() for item in path.rglob("*"))


def graybox_source_paths(workspace, build_name):
    assets = workspace / "assets"
    if build_name:
        version = build_name.removeprefix("build-")
        versioned_scene = assets / "game" / "scenes" / f"graybox-{build_name}.scene"
        versioned_script = assets / "game" / "scripts" / f"Build{version}Graybox.ts"
        if versioned_scene.is_file() and versioned_script.is_file():
            return versioned_script, versioned_scene
    graybox = assets / "graybox"
    scripts = [
        path for path in sorted(graybox.rglob("*"))
        if path.suffix.lower() in (".ts", ".js") and path.is_file()
    ]
    scenes = [
        path for path in sorted(graybox.rglob("*"))
        if path.suffix.lower() in (".scene", ".fire") and path.is_file()
    ]
    if len(scenes) == 1:
        scene = scenes[0]
    else:
        scene = next((path for path in scenes if path.stem.casefold() == "graybox"), None)
    return (scripts[0] if scripts else None), scene


def development_source_checks(workspace, graybox=False, *, graybox_sources=None):
    """Return mode-aware source delivery checks for the development review."""
    if not graybox:
        return [
            ("游戏脚本已交付", has_files(workspace / "assets" / "game" / "scripts"), "assets/game/scripts"),
            ("游戏场景已交付", has_files(workspace / "assets" / "game" / "scenes"), "assets/game/scenes"),
        ]
    script, scene = graybox_sources if graybox_sources is not None else graybox_source_paths(workspace, "")
    script_evidence = script.relative_to(workspace).as_posix() if script else "assets/graybox/*.ts"
    scene_evidence = scene.relative_to(workspace).as_posix() if scene else "assets/graybox/*.scene"
    return [
        ("灰盒玩法脚本已交付", script is not None, script_evidence),
        ("独立灰盒场景已交付", scene is not None, scene_evidence),
    ]


def graybox_scene_uuid(scene):
    metadata = read_json(scene.with_name(scene.name + ".meta")) if scene else None
    try:
        return str(uuid.UUID(metadata["uuid"]))
    except (KeyError, TypeError, ValueError, AttributeError):
        return ""


def public_failure_note(stage, error):
    detail = str(error)
    if isinstance(error, gameplay_qa.GameplayRegressionError):
        return "核心玩法回归未通过。请查看玩法回归报告中的关卡、输入步骤和实际状态。"
    if stage == "develop" and "Permission denied" in detail and "validation" in detail:
        return "创建新工程时遇到上一版浏览器缓存占用。已更新复制规则，请重新安排开发。"
    timed_out = isinstance(error, subprocess.TimeoutExpired) or "timed out after" in str(error)
    if timed_out:
        return {
            "develop": "开发 Agent 执行超时。已保留当前工程，请查看 Codex 日志后重试。",
            "build": "Cocos 构建超时。请查看构建日志后重试。",
            "test": "启动检查超时。请查看测试报告后重试。",
        }.get(stage, "任务执行超时，请查看失败诊断后重试。")
    if stage == "develop":
        return "开发 Agent 执行失败。请查看失败诊断和 Codex 日志。"
    if stage in ("level_queued", "level_design"):
        return "关卡策划 Agent 执行失败。请查看关卡策划记录后重试。"
    if stage == "main_review_level":
        return "主 Agent 未通过关卡方案验收。请补齐关卡参数或 QA 验收条件后重试。"
    if stage in ("ui_queued", "ui_design", "ui_pages_queued", "ui_pages_design"):
        return "UI 设计 Agent 执行失败。请查看 UI 运行日志后重试。"
    if stage == "main_review_ui":
        return "主 Agent 未通过 UI 验收。请查看主 Agent 验收报告并退回 UI 修改。"
    if stage in ("production_queued", "art_design"):
        return "美术 Agent 执行失败。已保留 UI 和现有素材，请查看素材制作记录后重试。"
    if stage == "asset_qa":
        return "UI 素材 QA 未通过。已保留正式素材和五页拼装证据，请按缺陷清单退回素材制作。"
    if stage == "motion_design":
        return "动画 Agent 执行失败。已保留美术交付，请查看动画制作记录后重试。"
    if stage == "audio_design":
        return "音效设计 Agent 执行失败。已保留美术和动画交付，请查看音效制作记录后重试。"
    if stage in ("main_review_art", "main_review_motion", "main_review_audio"):
        return "主 Agent 未通过素材验收。请查看对应验收报告并重新安排素材制作。"
    if stage in ("main_review_develop", "main_review_qa"):
        return "主 Agent 未通过本轮开发验收。请查看主 Agent 报告并重新安排开发。"
    if stage == "build":
        return "Cocos 构建失败。请查看失败诊断和构建日志。"
    if stage == "test":
        return "启动检查失败。请查看验收报告和测试日志。"
    return str(error)


def migrate_raw_failure_notes(db):
    rows = db.execute("SELECT * FROM jobs WHERE status='blocked'").fetchall()
    for row in rows:
        failure = read_json(folders(row)[0] / "failure.json") or {}
        if failure.get("message"):
            note = public_failure_note(failure.get("stage", "develop"), failure["message"])
            if note != row["note"]:
                db.execute("UPDATE jobs SET note=? WHERE id=?", (note, row["id"]))
                db.execute("UPDATE events SET note=? WHERE job=? AND note=?", (note, row["id"], row["note"]))


def migrate_asset_repair_failure_conversations(db):
    """Expose historical repair QA failures instead of leaving chat at revision_queued."""
    for row in db.execute("SELECT * FROM jobs WHERE status='blocked'").fetchall():
        version = approved_ui_version(row) or current_ui_version(row)
        if not version:
            continue
        failure = read_json(production_run_path(row, version) / "failure.json") or {}
        if failure.get("stage") not in ("asset_repair_queued", "asset_repair"):
            continue
        records = conversations(row)
        queued = [item for item in records if item.get("scope") == "asset"
                  and item.get("status") == "revision_queued"]
        if not queued:
            continue
        target = str(queued[-1].get("target", "asset"))
        if any(item.get("scope") == "asset" and item.get("target") == target
               and item.get("status") == "revision_failed" for item in records):
            continue
        request = read_json(asset_repair_queue_path(row, version)) or {}
        append_conversation(
            row, "asset", version, target, "agent",
            "单素材返修未通过 UI 素材 QA：" + str(failure.get("message", "候选素材不合格"))
            + "。候选图已保留为诊断证据，正式素材没有被覆盖；请按缺陷重新返修。",
            "revision_failed", repair_method=str(request.get("repairMethod", "auto")),
        )


def project_profile(row):
    return read_json(Path(row["root"]) / "project-profile.json") or {
        "engine": "cocos-creator", "engineLabel": "Cocos Creator",
        "device": "mobile", "deviceLabel": "手机",
        "orientation": "portrait", "orientationLabel": "竖屏",
        "productionMode": "standard", "productionModeLabel": "完整制作",
    }


def project_production_mode(row):
    mode = project_profile(row).get("productionMode", "standard")
    return mode if mode in ("standard", "prototype") else "standard"


def development_mode_path(row, attempt=None):
    number = int(row["attempt"] if attempt is None else attempt)
    return Path(row["root"]) / "10_runs" / "development" / f"build-{number:03d}" / "development-mode.json"


def development_build_mode(row):
    """Return the mode for this build without changing the project's production mode."""
    try:
        record = read_json(development_mode_path(row)) or {}
    except (KeyError, TypeError, ValueError):
        record = {}
    mode = record.get("mode")
    if mode in ("standard", "graybox"):
        return mode
    return "graybox" if project_production_mode(row) == "prototype" else "standard"


def write_development_mode(row, mode):
    if mode not in ("standard", "graybox"):
        raise ValueError("不支持的开发构建模式。")
    write_json(development_mode_path(row), {
        "schema": 1,
        "mode": mode,
        "build": f"build-{row['attempt']:03d}",
        "createdAt": now_iso(),
    })


def migrate_completed_graybox_gates(db):
    """Return legacy graybox builds to user review instead of treating them as final games."""
    rows = db.execute("SELECT * FROM jobs WHERE status='done'").fetchall()
    for row in rows:
        if (project_production_mode(row) != "standard"
                or development_build_mode(row) != "graybox"
                or (folders(row)[0] / "graybox-approval.json").is_file()):
            continue
        note = (f"灰盒 build-{row['attempt']:03d} 已完成玩法与关卡验证，等待你试玩；"
                "可继续提交灰盒修改，确认通过后再进入 UI 设计。")
        db.execute("UPDATE jobs SET status='review',note=? WHERE id=?", (note, row["id"]))
        db.execute("INSERT INTO events VALUES (?,?,?,?)", (row["id"], time.time(), "review", note))


def qa_requires_ui_fidelity(row):
    """Formal UI matching is a standard-production gate, not a graybox gate."""
    return project_production_mode(row) == "standard" and development_build_mode(row) != "graybox"


def project_profile_instruction(row):
    profile = project_profile(row)
    return (f"项目固定规格：游戏引擎为 {profile['engineLabel']}，运行设备为 {profile['deviceLabel']}，"
            f"屏幕方向为 {profile['orientationLabel']}。PRD、UI 安全区、操作方式和验收条件必须符合这些规格。")


def save_project(row, approved=None):
    root = Path(row["root"])
    run, engine, build, qa = folders(row)
    prd_version = latest_prd_version(row)
    profile = project_profile(row)
    record = {
        "id": row["id"], "title": row["title"], "attempt": row["attempt"],
        "current_build": f"build-{row['attempt']:03d}",
        "brief": f"01_product/prd/{prd_version}/PRD.md" if prd_version else None,
        "profile": profile,
        "approved_inputs": {
            "prd": prd_version,
            "ui": approved_ui_version(row),
            "production": approved_production_version(row),
        },
        "git": {
            "repository": configured_git_remote(),
            "projectFolder": root.name,
            "tag": f"{root.name}-build-{row['attempt']:03d}",
        },
        "development_run": run.relative_to(root).as_posix(),
        "cocos": engine.relative_to(root).as_posix(),
        "build": (build / "game").relative_to(root).as_posix(),
        "qa": qa.relative_to(root).as_posix(),
        "ui_reference": Path(row["design"]).relative_to(root).as_posix() if row["design"] else None,
        "approved_build": f"build-{row['attempt']:03d}" if approved else None,
    }
    write_json(root / "project.json", record)


def current_ui_version(row):
    if not row["design"]:
        return None
    try:
        parts = Path(row["design"]).resolve().relative_to(Path(row["root"]).resolve()).parts
        return parts[1] if len(parts) > 2 and parts[0] == "02_ui" and re.fullmatch(r"v\d+\.\d+", parts[1]) else None
    except (OSError, ValueError):
        return None


def approved_ui_version(row):
    version = current_ui_version(row)
    if not version:
        return None
    approval = read_json(Path(row["root"]) / "02_ui" / version / "approval.json") or {}
    return version if approval.get("status") == "approved" else None


def stage_ui_reference(row, value, version):
    """Copy an optional user reference into the immutable inputs for one UI task."""
    if not value.strip():
        return None
    source = clean_path(value)
    if (not source.is_absolute() or not source.is_file()
            or source.suffix.lower() not in UI_IMAGE_SUFFIXES):
        raise ValueError("请选择有效的 UI 参考图片（PNG、JPG 或 WebP）。")
    if source.stat().st_size > 25 * 1024 * 1024:
        raise ValueError("UI 参考图片不能超过 25 MB。")
    inputs = ui_run_path(row, version) / "inputs"
    inputs.mkdir(parents=True, exist_ok=True)
    target = inputs / ("user-reference" + source.suffix.lower())
    if source.resolve() != target.resolve():
        shutil.copy2(source, target)
    return target


def ui_reference_inputs(row, version):
    inputs = ui_run_path(row, version) / "inputs"
    return sorted(path for path in inputs.glob("user-reference.*")
                  if path.is_file() and path.suffix.lower() in UI_IMAGE_SUFFIXES)


UI_REFERENCE_MODES = {
    "none": "本轮没有补充参考图；应以新 PRD、本轮关卡变更和上一版 UI 为基线做增量设计，禁止无理由重做已有页面。",
    "element": "严格参考局部组件：必须采用参考图中主体的轮廓、比例、开口、材质、标签和进度信息布局，再融入当前页面。",
    "layout": "严格参考页面布局：必须采用参考图的区域层级、相对位置、留白和视觉动线，具体内容按玩法替换。",
    "style": "严格参考画风配色：必须采用参考图的色板、描边、材质、光影和视觉精细度，布局按玩法调整。",
    "full": "全面严格参考：除玩法必需的文字和交互差异外，构图、组件、比例、材质和配色都应尽量忠实于参考图。",
}


def save_ui_task_request(row, version, feedback, reference_mode):
    mode = reference_mode or "element"
    if mode not in UI_REFERENCE_MODES:
        raise ValueError("请选择有效的参考图用途。")
    inputs = ui_run_path(row, version) / "inputs"
    inputs.mkdir(parents=True, exist_ok=True)
    payload = {
        "feedback": feedback.strip(),
        "referenceMode": mode,
        "referenceRequirement": UI_REFERENCE_MODES[mode],
        "createdAt": now_iso(),
    }
    write_json(inputs / "request.json", payload)
    return payload


def ui_task_request(row, version):
    request = read_json(ui_run_path(row, version) / "inputs" / "request.json") or {}
    feedback = str(request.get("feedback") or row["feedback"]).strip()
    mode = request.get("referenceMode", "element")
    if mode not in UI_REFERENCE_MODES:
        mode = "element"
    return feedback, mode, UI_REFERENCE_MODES[mode]


def resumable_ui_pages(row):
    version = current_ui_version(row)
    if not version:
        return False
    run = ui_run_path(row, version)
    failure = read_json(run / "failure.json") or {}
    semantic_review = read_json(run / "ui-page-review.json") or {}
    screens = run / "pages-workspace" / "screens"
    required = ("start.png", "level-select.png", "gameplay.png", "result-win.png", "result-lose.png")
    return (row["status"] == "blocked" and failure.get("stage") == "ui_pages_design"
            and semantic_review.get("passed") is not False
            and all((screens / name).is_file() for name in required))


def resumable_ui_reference_version(row, history):
    if row["status"] != "blocked":
        return None
    last_stage = next((event["status"] for event in reversed(history)
                       if event["status"] not in ("blocked", "cleanup")), None)
    if last_stage not in ("ui_design", "main_review_ui"):
        return None
    root = Path(row["root"])
    processed = next_ui_version(root)
    major, minor = processed[1:].split(".")
    version = f"v{major}.{int(minor) - 1}"
    base = current_ui_version(row)
    if version == base:
        return None
    run = ui_run_path(row, version)
    workspace = run / "reference-workspace"
    assignment = read_json(run / "reference-assignment.json") or {}
    plan = read_json(workspace / "ui-change-plan.json") or {}
    if (assignment.get("task_id") != f"{row['id']}:ui-reference:{version}"
            or plan.get("baseUiVersion") != base
            or plan.get("mode") not in (("incremental", "redesign") if base else ("initial", "incremental", "redesign"))
            or not (workspace / "reference-brief.md").is_file()
            or not png_dimensions(workspace / "ui-reference.png")
            or read_development_result(workspace / "result.json") is None):
        return None
    try:
        matches_prd = (workspace / "PRD.md").read_text(encoding="utf-8") == row["brief"].replace("\r\n", "\n")
    except OSError:
        return None
    return version if matches_prd else None


def next_ui_version(root):
    versions = []
    for path in (root / "02_ui").glob("v*.*"):
        match = re.fullmatch(r"v(\d+)\.(\d+)", path.name)
        if match:
            versions.append((int(match.group(1)), int(match.group(2))))
    major, minor = max(versions, default=(0, 0))
    return f"v{major}.{minor + 1}"


def update(job, status, note):
    with closing(connect()) as db, db:
        db.execute("UPDATE jobs SET status=?, note=? WHERE id=?", (status, note, job))
        db.execute("INSERT INTO events VALUES (?, ?, ?, ?)", (job, time.time(), status, note))
        row = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
        refresh_project_archive(db, job)
    if row:
        outcome = {
            "review": "awaiting_user",
            "done": "passed",
            "blocked": "failed",
        }.get(status, "running")
        record_run(row, status, note, outcome)


def open_development_result(path):
    if os.name != "nt":
        return path.open(encoding="utf-8-sig")

    import _winapi
    import msvcrt

    # Permit shared writes and delete access during a result read on Windows.
    file_share_read_write_delete = 0x01 | 0x02 | 0x04
    handle = _winapi.CreateFile(
        str(path), _winapi.GENERIC_READ, file_share_read_write_delete,
        0, _winapi.OPEN_EXISTING, 0, 0,
    )
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        _winapi.CloseHandle(handle)
        raise
    return os.fdopen(descriptor, encoding="utf-8-sig")


def read_development_result(path):
    try:
        with open_development_result(path) as source:
            value = json.load(source)
    except (FileNotFoundError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    except OSError as error:
        if getattr(error, "winerror", None) in (32, 33):
            return None
        raise
    if isinstance(value, dict) and isinstance(value.get("summary"), str) and value["summary"].strip():
        return value
    return None


def run_command(args, folder, log, timeout, valid=(0,), prompt=None,
                completion_file=None, completion_grace=2):
    job_id = getattr(TASK_CONTEXT, "job_id", None)
    if job_id and task_cancelled(job_id):
        raise TaskCancelled("任务已由用户手动停止。")
    with log.open("ab") as output:
        process = subprocess.Popen(
            args, cwd=folder, stdin=subprocess.PIPE if prompt is not None else None,
            stdout=output, stderr=subprocess.STDOUT,
        )
        if job_id:
            with TASK_PROCESS_LOCK:
                ACTIVE_TASK_PROCESSES[job_id] = process
        completed_from_file = False
        result = None
        try:
            if completion_file is None:
                process.communicate(input=prompt, timeout=timeout)
            else:
                completion_file = Path(completion_file)
                if prompt is not None:
                    process.stdin.write(prompt)
                    process.stdin.close()
                    process.stdin = None
                deadline = time.monotonic() + timeout
                ready_since = None
                while process.poll() is None:
                    result = read_development_result(completion_file)
                    if result is not None:
                        ready_since = ready_since or time.monotonic()
                        if time.monotonic() - ready_since >= completion_grace:
                            completed_from_file = True
                            terminate_process_tree(process)
                            process.wait()
                            break
                    else:
                        ready_since = None
                    if time.monotonic() >= deadline:
                        raise subprocess.TimeoutExpired(args, timeout)
                    time.sleep(0.5)
        except Exception:
            terminate_process_tree(process)
            process.wait()
            raise
        finally:
            if job_id:
                with TASK_PROCESS_LOCK:
                    if ACTIVE_TASK_PROCESSES.get(job_id) is process:
                        ACTIVE_TASK_PROCESSES.pop(job_id, None)
    if job_id and task_cancelled(job_id):
        raise TaskCancelled("任务已由用户手动停止。")
    if not completed_from_file and process.returncode not in valid:
        raise RuntimeError(f"命令退出码 {process.returncode}，详情见 {log.name}")
    if completion_file is not None and not completed_from_file:
        deadline = time.monotonic() + 5
        while result is None:
            if job_id and task_cancelled(job_id):
                raise TaskCancelled("任务已由用户手动停止。")
            result = read_development_result(completion_file)
            if result is not None or time.monotonic() >= deadline:
                break
            time.sleep(0.2)
    return result


def git_capture(args, folder, *, check=True, timeout=120):
    result = subprocess.run(
        ["git", *args], cwd=folder, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )
    if check and result.returncode:
        detail = (result.stderr or result.stdout or f"exit {result.returncode}").strip()
        raise RuntimeError(f"Git 操作失败：{detail}")
    return result


def screenshot_has_rendered_content(path):
    """Reject uniform loading frames before visual QA captures a page."""
    with Image.open(path) as source:
        image = source.convert("RGB").resize((64, 64))
        extrema = image.getextrema()
        channel_range = max(high - low for low, high in extrema)
        colors = image.getcolors(maxcolors=64 * 64)
    return channel_range >= 12 and (colors is None or len(colors) >= 8)


def screenshot_change_ratio(before, after, threshold=16):
    """Return the share of pixels that visibly changed between two captures."""
    with Image.open(before) as first_source, Image.open(after) as second_source:
        first = first_source.convert("RGB")
        second = second_source.convert("RGB").resize(first.size)
        difference = ImageChops.difference(first, second).convert("L")
        histogram = difference.histogram()
    changed = sum(histogram[threshold:])
    return changed / max(1, first.width * first.height)


def wait_for_rendered_screenshot(page, target, timeout_ms=90000, baseline=None):
    """Wait for a real rendered frame and, optionally, a page transition."""
    deadline = time.monotonic() + timeout_ms / 1000
    first_rendered_at = None
    while time.monotonic() < deadline:
        page.screenshot(path=target)
        if screenshot_has_rendered_content(target):
            if baseline is not None:
                if screenshot_change_ratio(baseline, target) >= 0.05:
                    return
            else:
                # Cocos displays a non-uniform logo splash before the real scene.
                # Require a stable observation window after the first rendered
                # pixels so that QA never treats that splash as the home page.
                first_rendered_at = first_rendered_at or time.monotonic()
                if time.monotonic() - first_rendered_at >= QA_STABLE_CAPTURE_SECONDS:
                    return
        else:
            first_rendered_at = None
        page.wait_for_timeout(2000)
    if baseline is None:
        raise RuntimeError("游戏画面在 90 秒内始终停留在纯色加载帧。")
    raise RuntimeError("点击开始后画面在 90 秒内没有进入新的游戏页面。")


def enter_gameplay_from_start_page(page, canvas, baseline, target, timeout_ms=90000, click_points=None):
    """Try common primary-CTA positions until the canvas visibly transitions.

    Cocos buttons live inside one canvas, so Playwright cannot locate them by
    accessible name. Games also place their start button at different heights;
    a single hard-coded click creates false startup failures.
    """
    box = canvas.bounding_box()
    if not box:
        raise RuntimeError("游戏画布不可点击，无法执行开始游戏检查。")
    deadline = time.monotonic() + timeout_ms / 1000
    point_index = 0
    click_points = click_points or QA_START_CLICK_POINTS
    while time.monotonic() < deadline:
        x_ratio, y_ratio = click_points[point_index % len(click_points)]
        page.mouse.click(
            box["x"] + box["width"] * x_ratio,
            box["y"] + box["height"] * y_ratio,
        )
        point_index += 1
        observation_deadline = min(deadline, time.monotonic() + 6)
        while time.monotonic() < observation_deadline:
            page.wait_for_timeout(1000)
            page.screenshot(path=target)
            if (screenshot_has_rendered_content(target)
                    and screenshot_change_ratio(baseline, target) >= 0.05):
                return
    raise RuntimeError(
        "已尝试多个常见开始按钮区域，画面在 90 秒内仍未进入新的游戏页面。"
    )


def append_managed_file(path, marker, content):
    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    missing = [line for line in content.rstrip().splitlines() if line and line not in existing.splitlines()]
    if not missing:
        return
    prefix = existing.rstrip()
    addition = "\n".join(missing)
    path.write_text((prefix + "\n\n" if prefix else "") + addition + "\n", encoding="utf-8")


def configured_git_remote():
    settings = read_json(SETTINGS) or {}
    return str(settings.get("git") or "").strip()


def configured_reference_audio_library():
    settings = read_json(SETTINGS) or {}
    configured = str(settings.get("audioLibrary") or "").strip()
    if not configured:
        return None
    candidate = clean_path(configured)
    required = ("README.md", "音效逐条说明.md", "来源索引.md")
    if (candidate.is_absolute() and candidate.is_dir()
            and all((candidate / name).is_file() for name in required)
            and (candidate / "音频").is_dir()):
        return candidate.resolve()
    return None


GAME_DESIGN_CATEGORY_KEYWORDS = (
    ("01 益智解谜类", ("益智", "解谜", "拼图", "找茬", "迷宫", "拉针", "水管", "记忆", "停车")),
    ("02 合成类", ("合成", "merge", "升级物品", "二合一")),
    ("03 消除类", ("消除", "三消", "槽位", "配对", "连消", "收纳", "分类", "麻将", "羊了个羊")),
    ("04 跑酷跳跃与躲避类", ("跑酷", "跳跃", "躲避", "奔跑", "runner", "障碍")),
    ("05 射击与打砖块类", ("射击", "打砖块", "子弹", "炮塔", "弹幕", "瞄准")),
    ("06 动作战斗类", ("动作", "战斗", "攻击", "技能", "敌人", "boss", "连招")),
    ("07 棋牌卡牌与回合对弈类", ("棋牌", "卡牌", "麻将", "扑克", "回合", "棋盘", "对弈")),
    ("08 生存对抗类", ("生存", "对抗", "竞技", "淘汰", "多人")),
    ("09 音乐节奏类", ("音乐", "节奏", "音符", "拍点")),
    ("10 体育与驾驶类", ("体育", "驾驶", "赛车", "足球", "篮球", "车辆")),
    ("11 放置养成类", ("放置", "养成", "挂机", "经营", "成长")),
)


def configured_game_design_library():
    settings = read_json(SETTINGS) or {}
    configured = str(settings.get("gameDesignLibrary") or "").strip()
    if not configured:
        return None
    candidate = clean_path(configured)
    categories = [path for path in candidate.glob("[0-9][0-9] *") if path.is_dir()]
    if (candidate.is_absolute() and candidate.is_dir() and (candidate / "README.md").is_file()
            and categories
            and all((path / "关卡设计" / "README.md").is_file() for path in categories)
            and all((path / "动效" / "README.md").is_file() for path in categories)):
        return candidate.resolve()
    return None


def classify_game_design_category(text, library=None):
    """Choose one reference category from project title and approved PRD text."""
    normalized = str(text or "").lower()
    scores = []
    for index, (category, keywords) in enumerate(GAME_DESIGN_CATEGORY_KEYWORDS):
        score = sum(normalized.count(keyword.lower()) for keyword in keywords)
        scores.append((score, -index, category))
    selected = max(scores)[2] if any(score for score, _, _ in scores) else "12 综合与其他"
    if library and not (Path(library) / selected).is_dir():
        selected = "12 综合与其他"
    return selected


def prepare_game_design_reference(library, context, destination, area):
    """Copy a small, read-only category evidence bundle into an agent workspace."""
    if area not in {"关卡设计", "动效"}:
        raise ValueError("不支持的游戏设计资料类型。")
    library = Path(library).resolve()
    category = classify_game_design_category(context, library)
    category_root = library / category
    area_root = category_root / area
    destination = Path(destination)
    documents = destination / "documents"
    documents.mkdir(parents=True, exist_ok=True)
    sources = [
        (library / "README.md", "collection-README.md"),
        (category_root / "README.md", "category-README.md"),
    ]
    sources.extend((path, f"{area}-{path.name}") for path in sorted(area_root.glob("*.md")))
    copied = []
    for source, name in sources:
        if not source.is_file():
            continue
        target = documents / name
        shutil.copy2(source, target)
        copied.append(target.relative_to(destination).as_posix())
    source_files = [path for path in area_root.rglob("*") if path.is_file() and path.suffix.lower() != ".md"]
    manifest = {
        "schema": 1,
        "category": category,
        "area": area,
        "libraryRoot": str(library),
        "documents": copied,
        "archivedSourceFileCount": len(source_files),
        "policy": (
            "资料仅用于比较设计变量、触发逻辑、时序与难度节奏；不得复制第三方关卡数据、"
            "美术、品牌或未经授权的原始动画到交付项目。必须记录采用、改造和拒绝理由。"
        ),
    }
    write_json(destination / "library.json", manifest)
    return manifest


def ensure_games_repository(projects_root, remote=None):
    remote = (remote or configured_git_remote()).strip()
    if not remote:
        raise RuntimeError("请先在工作台设置中填写游戏项目 Git 仓库地址。")
    projects_root = Path(projects_root).resolve()
    projects_root.mkdir(parents=True, exist_ok=True)
    if not shutil.which("git"):
        raise RuntimeError("找不到 Git，请先安装 Git for Windows。")
    if not (projects_root / ".git").is_dir():
        result = git_capture(["init", "-b", "main"], projects_root, check=False)
        if result.returncode:
            git_capture(["init"], projects_root)
            git_capture(["branch", "-M", "main"], projects_root)
    append_managed_file(projects_root / ".gitignore", "# Zaoqu Studio generated state", GITIGNORE_BLOCK)
    append_managed_file(projects_root / ".gitattributes", "# Zaoqu Studio large assets", GITATTRIBUTES_BLOCK)
    git_capture(["lfs", "install", "--local"], projects_root)
    current = git_capture(["remote", "get-url", "origin"], projects_root, check=False)
    if current.returncode:
        git_capture(["remote", "add", "origin", remote], projects_root)
    elif current.stdout.strip() != remote:
        git_capture(["remote", "set-url", "origin", remote], projects_root)
    if git_capture(["config", "user.name"], projects_root, check=False).returncode:
        git_capture(["config", "user.name", "Zaoqu Studio"], projects_root)
    if git_capture(["config", "user.email"], projects_root, check=False).returncode:
        git_capture(["config", "user.email", "zaoq-studio@local"], projects_root)
    return projects_root


def prepare_development_workspace(row, workspace):
    """Create the Cocos worktree once, then keep editing the same directory."""
    workspace = Path(workspace)
    if (workspace / "assets").is_dir() and (workspace / "settings").is_dir():
        return "reused"
    if workspace.exists():
        raise RuntimeError(f"固定 Cocos 工作区不完整，请人工检查后重试：{workspace}")
    legacy_root = Path(row["root"]) / "06_cocos"
    legacy = sorted(
        (path for path in legacy_root.glob("build-*/game")
         if (path / "assets").is_dir() and (path / "settings").is_dir()),
        key=lambda path: path.parent.name, reverse=True,
    )
    workspace.parent.mkdir(parents=True, exist_ok=True)
    if legacy:
        shutil.move(str(legacy[0]), str(workspace))
        source = f"migrated:{legacy[0].parent.name}"
    else:
        shutil.copytree(row["project"], workspace, ignore=PROJECT_COPY_IGNORE)
        source = "template"
    nested_git = workspace / ".git"
    if nested_git.is_dir() and nested_git.parent == workspace:
        shutil.rmtree(nested_git)
    return source


def commit_project_version(row, summary):
    """Commit one project's current folder to the shared games monorepo and push it."""
    project_root = Path(row["root"]).resolve()
    repository = ensure_games_repository(project_root.parent)
    relative = project_root.relative_to(repository)
    if len(relative.parts) != 1:
        raise RuntimeError("游戏项目必须直接位于共享 Git 仓库根目录下。")
    build = f"build-{row['attempt']:03d}"
    git_capture(["add", "--", ".gitignore", ".gitattributes", relative.as_posix()], repository, timeout=600)
    staged = git_capture(["diff", "--cached", "--quiet"], repository, check=False)
    if staged.returncode not in (0, 1):
        raise RuntimeError("Git 无法检查待提交内容。")
    if staged.returncode == 1:
        git_capture(["commit", "-m", f"game({project_root.name}): {build} {summary}"], repository, timeout=600)
    commit = git_capture(["rev-parse", "HEAD"], repository).stdout.strip()
    tag = f"{project_root.name}-{build}"
    git_capture(["tag", "-f", tag, commit], repository)
    git_capture(["push", "-u", "origin", "HEAD:main"], repository, timeout=900)
    git_capture(["push", "origin", f"refs/tags/{tag}", "--force"], repository, timeout=900)
    record = {
        "schema": 1, "repository": configured_git_remote(),
        "projectFolder": relative.as_posix(), "build": build,
        "commit": commit, "tag": tag, "pushedAt": now_iso(),
    }
    run = project_root / "10_runs" / "development" / build
    write_json(run / "git-version.json", record)
    return record


def ui_run_path(row, version):
    return Path(row["root"]) / "10_runs" / "ui" / version


def production_run_path(row, version):
    return Path(row["root"]) / "10_runs" / "production" / version


def latest_production_retry_request(run):
    """Return the newest explicit production-retry request and its archive folder."""
    history = Path(run) / "retry-history"
    if not history.is_dir():
        return {}, None
    for folder in sorted((path for path in history.iterdir() if path.is_dir()),
                         key=lambda path: path.name, reverse=True):
        request = read_json(folder / "request.json")
        if isinstance(request, dict) and str(request.get("feedback", "")).strip():
            return request, folder
    return {}, None


def production_retry_target_errors(manifest, plan):
    """Validate the art agent's feedback-scoped replacement declaration."""
    if not isinstance(plan, dict) or plan.get("schema") != 1:
        return ["素材返工缺少 repair-targets.json 或 schema=1"]
    if not isinstance(plan.get("artRequired"), bool):
        return ["repair-targets.json 的 artRequired 必须是布尔值"]
    targets = plan.get("assets")
    if not isinstance(targets, list):
        return ["repair-targets.json 的 assets 必须是数组"]
    contracts_by_id = {
        str(item.get("id")): item for item in manifest.get("assets", [])
        if isinstance(item, dict) and item.get("delivery") == "file"
    }
    contracts_by_file = {
        str(item.get("filename", "")).replace("\\", "/"): item
        for item in contracts_by_id.values()
    }
    errors = []
    seen = set()
    for index, target in enumerate(targets, 1):
        if not isinstance(target, dict):
            errors.append(f"素材返工目标第 {index} 项不是对象")
            continue
        asset_id = str(target.get("assetId", ""))
        filename = str(target.get("filename", "")).replace("\\", "/")
        reason = str(target.get("reason", "")).strip()
        contract = contracts_by_id.get(asset_id)
        if not contract or contracts_by_file.get(filename) is not contract:
            errors.append(f"素材返工目标不在批准合同中：{asset_id or filename or index}")
            continue
        if filename in seen:
            errors.append(f"素材返工目标重复：{filename}")
        seen.add(filename)
        if not reason:
            errors.append(f"素材返工目标缺少与用户意见对应的原因：{filename}")
    if plan.get("artRequired") and not targets:
        errors.append("本轮声明需要返修美术，但没有列出具体素材")
    if not plan.get("artRequired") and targets:
        errors.append("本轮声明无需返修美术时不得列出替换素材")
    return errors


def extend_asset_contract_for_qa_repair(manifest, targets, asset_folder):
    """Add QA-requested split layers to an old contract after their PNGs exist.

    UI asset QA can discover that one baked sprite must become multiple independent
    layers. Those are legitimate new contract entries, but only the exact QA targets
    may be added and every new entry must already have a decodable PNG deliverable.
    """
    if not isinstance(manifest, dict) or not isinstance(manifest.get("assets"), list):
        return [], ["无法扩展无效的素材合同"]
    asset_folder = Path(asset_folder)
    ids = {str(item.get("id", "")): item for item in manifest["assets"] if isinstance(item, dict)}
    files = {str(item.get("filename", "")): item for item in manifest["assets"] if isinstance(item, dict)}
    added = []
    errors = []
    for target in targets if isinstance(targets, list) else []:
        if not isinstance(target, dict):
            continue
        asset_id = str(target.get("assetId", "")).strip()
        filename = str(target.get("filename", "")).replace("\\", "/").strip()
        reason = str(target.get("reason", "")).strip()
        if asset_id in ids:
            existing = ids[asset_id]
            delivered_dimensions = png_dimensions(asset_folder / filename)
            if (str(existing.get("filename", "")) == filename and delivered_dimensions
                    and list(delivered_dimensions) != existing.get("dimensions")):
                existing["dimensions"] = list(delivered_dimensions)
                existing["notes"] = (str(existing.get("notes", "")).rstrip()
                                     + " QA 返修已按正式交付 PNG 同步画布尺寸。").strip()
            if "全不透明" in reason or "不透明基准" in reason:
                existing["alphaMode"] = "opaque"
                existing["notes"] = (str(existing.get("notes", "")).rstrip()
                                     + " QA 合同覆盖：本构图基准要求全不透明。").strip()
            continue
        if (not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", asset_id)
                or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*\.png", filename)
                or Path(filename).name != filename):
            errors.append(f"QA 新增素材名称无效：{asset_id or filename}")
            continue
        if filename in files:
            errors.append(f"QA 新增素材文件名与旧合同冲突：{filename}")
            continue
        dimensions = png_dimensions(asset_folder / filename)
        if not dimensions:
            errors.append(f"QA 新增素材缺少可解码 PNG：{filename}")
            continue
        contract = {
            "id": asset_id,
            "filename": filename,
            "delivery": "file",
            "source": "ui",
            "required": True,
            "dimensions": [dimensions[0], dimensions[1]],
            "renderMode": "sprite",
            "nineSlice": None,
            "mustUse": True,
            "allowSparseCanvas": any(
                token in reason for token in ("同坐标", "独立分层", "前爪层", "锚点")
            ),
            "alphaMode": "transparent" if "透明" in reason else None,
            "notes": "UI 素材 QA 返修新增的独立分层：" + reason,
        }
        manifest["assets"].append(contract)
        ids[asset_id] = contract
        files[filename] = contract
        added.append(contract)
    return added, errors


def ui_asset_qa_repair_feedback(report, targets=None):
    """Turn one failed UI asset QA report into an executable art-repair brief."""
    targets = targets if targets is not None else (
        report.get("repairTargets", []) if isinstance(report, dict) else []
    )
    defects = report.get("defects", []) if isinstance(report, dict) else []
    target_lines = []
    for item in targets:
        if not isinstance(item, dict):
            continue
        asset_id = str(item.get("assetId", "")).strip()
        filename = str(item.get("filename", "")).strip()
        reason = str(item.get("reason", "")).strip()
        if asset_id and filename and reason:
            target_lines.append(f"- {asset_id} ({filename})：{reason}")
    defect_lines = []
    for item in defects:
        if not isinstance(item, dict):
            continue
        defect_lines.append(
            f"- [{item.get('severity', 'major')}] {item.get('id', 'QA')} "
            f"{item.get('page', '')}：预期 {item.get('expected', '')}；实际 {item.get('actual', '')}"
        )
    return (
        "UI 素材 QA 未通过。必须保留当前已通过素材，只返修下列 repairTargets；"
        "不得整体重绘、不得更换未列出的正式素材。返修完成后必须重新执行五页 UI 素材 QA。\n\n"
        "QA 缺陷：\n" + "\n".join(defect_lines) + "\n\n"
        "强制返修目标：\n" + "\n".join(target_lines)
    ).strip()


def ui_asset_qa_fingerprint(report):
    """Identify one QA verdict so repaired candidates are not reused for a newer verdict."""
    if not isinstance(report, dict):
        return ""
    payload = {
        "passed": report.get("passed"),
        "defects": report.get("defects", []),
        "repairTargets": report.get("repairTargets", []),
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def ui_asset_qa_gate_asset_ids(report):
    """Return only assets implicated by blocking or major QA defects."""
    defects = report.get("defects", []) if isinstance(report, dict) else []
    return {
        str(asset_id).strip()
        for defect in defects
        if isinstance(defect, dict) and defect.get("severity") in ("blocking", "major")
        for asset_id in defect.get("assetIds", [])
        if str(asset_id).strip()
    }


def ui_asset_qa_gate_signature(report):
    """Track the blocking/major asset set without volatile defect grouping or wording."""
    gate_asset_ids = ui_asset_qa_gate_asset_ids(report)
    encoded = json.dumps(
        sorted(gate_asset_ids),
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def ui_asset_qa_auto_repair_block_reason(report, marker_data=None):
    """Explain why a failed QA report must not start another automatic repair."""
    if not isinstance(report, dict) or report.get("passed") is not False:
        return "not_failed"
    gate_asset_ids = ui_asset_qa_gate_asset_ids(report)
    if not gate_asset_ids:
        return "minor_only"
    if len(gate_asset_ids) > UI_ASSET_QA_AUTO_REPAIR_MAX_TARGETS:
        return "too_many_targets"
    attempts = int((marker_data or {}).get("attempts", 0) or 0)
    if attempts >= UI_ASSET_QA_AUTO_REPAIR_MAX_ATTEMPTS:
        return "attempt_limit"
    return ""


def queue_ui_asset_qa_repair(row, report, source_stage="asset_qa", automatic=True):
    """Archive a failed QA report and queue a target-scoped production repair request."""
    version = approved_ui_version(row) or current_ui_version(row)
    if not version:
        raise ValueError("当前项目没有可返修的 UI 版本。")
    targets = [
        {
            "assetId": str(item.get("assetId", "")).strip(),
            "filename": str(item.get("filename", "")).replace("\\", "/").strip(),
            "reason": str(item.get("reason", "")).strip(),
        }
        for item in (report.get("repairTargets", []) if isinstance(report, dict) else [])
        if isinstance(item, dict)
    ]
    targets = [item for item in targets if all(item.values())]
    gate_asset_ids = ui_asset_qa_gate_asset_ids(report)
    targets = [item for item in targets if item["assetId"] in gate_asset_ids]
    if not targets:
        raise ValueError("UI 素材 QA 报告没有可执行的 repairTargets。")
    run = production_run_path(row, version)
    run.mkdir(parents=True, exist_ok=True)
    archive = run / "retry-history" / str(int(time.time() * 1000))
    archive.mkdir(parents=True, exist_ok=True)
    request = {
        "schema": 1,
        "version": version,
        "requestedAt": now_iso(),
        "sourceStage": source_stage,
        "automatic": bool(automatic),
        "qaFingerprint": ui_asset_qa_fingerprint(report),
        "qaGateSignature": ui_asset_qa_gate_signature(report),
        "feedback": ui_asset_qa_repair_feedback(report, targets),
        "repairTargets": targets,
        "uiAssetQaDefects": report.get("defects", []),
    }
    write_json(archive / "request.json", request)
    write_json(archive / "ui-asset-qa.json", report)
    (run / "ui-asset-qa-request.json").unlink(missing_ok=True)
    approval = run / "approval.json"
    if approval.is_file():
        shutil.copy2(approval, archive / "previous-approval.json")
        approval.unlink()
    return version, run, archive, request


def level_run_path(row, version=None):
    return Path(row["root"]) / "10_runs" / "level" / (version or current_prd_version(row) or latest_prd_version(row) or "draft")


def version_number(value):
    match = re.fullmatch(r"v(\d+)\.(\d+)", str(value or ""))
    return (int(match.group(1)), int(match.group(2))) if match else None


def previous_level_version(row, version):
    """Return the latest older level handoff so expansions preserve shipped work."""
    current = version_number(version)
    if not current:
        return None
    levels_root = Path(row["root"]) / "01_product" / "levels"
    candidates = []
    for folder in levels_root.glob("v*.*"):
        number = version_number(folder.name)
        if (number and number < current and (folder / "level-plan.json").is_file()
                and (folder / "LEVEL-DESIGN.md").is_file()):
            candidates.append((number, folder.name))
    return max(candidates, default=(None, None))[-1]


def level_continuity_errors(previous_plan, plan, change_plan):
    """Reject level expansions that silently drop or rewrite existing levels."""
    errors = []
    if not isinstance(change_plan, dict):
        return ["缺少关卡变更计划"]
    for field in ("changeType", "preservedLevelIds", "addedLevelIds", "modifiedLevelIds",
                  "requiredUiChanges", "requiredAssetChanges"):
        if field not in change_plan:
            errors.append(f"关卡变更计划缺少 {field}")
    if not isinstance(plan, dict) or not isinstance(plan.get("levels"), list) or not plan["levels"]:
        errors.append("缺少有效关卡列表")
        return errors
    ids = [str(level.get("id")) for level in plan["levels"] if isinstance(level, dict)]
    if len(ids) != len(set(ids)):
        errors.append("关卡 ID 重复")
    if not previous_plan:
        if change_plan.get("changeType") != "initial":
            errors.append("首版关卡必须标记 changeType=initial")
        return errors
    previous_levels = previous_plan.get("levels", []) if isinstance(previous_plan, dict) else []
    previous_by_id = {str(level.get("id")): level for level in previous_levels if isinstance(level, dict)}
    current_by_id = {str(level.get("id")): level for level in plan["levels"] if isinstance(level, dict)}
    preserved = {str(value) for value in change_plan.get("preservedLevelIds", [])}
    modified = {str(value) for value in change_plan.get("modifiedLevelIds", [])}
    added = {str(value) for value in change_plan.get("addedLevelIds", [])}
    missing = set(previous_by_id) - set(current_by_id)
    if missing:
        errors.append("扩展方案删除了已有的关卡：" + ", ".join(sorted(missing)))
    unclassified = set(previous_by_id) - preserved - modified
    if unclassified:
        errors.append("已有的关卡未标记保留或修改：" + ", ".join(sorted(unclassified)))
    changed_preserved = [level_id for level_id in preserved - modified
                         if level_id in previous_by_id and current_by_id.get(level_id) != previous_by_id[level_id]]
    if changed_preserved:
        errors.append("标记为保留的关卡被改写：" + ", ".join(sorted(changed_preserved)))
    actual_added = set(current_by_id) - set(previous_by_id)
    if added != actual_added:
        errors.append("addedLevelIds 与实际新增关卡不一致")
    if change_plan.get("changeType") == "extension" and not actual_added:
        errors.append("扩展版本没有新增关卡")
    return errors


def produce_level_design(row):
    """Turn the approved PRD into a separate, archived level-design handoff."""
    root = Path(row["root"])
    version = current_prd_version(row) or latest_prd_version(row)
    if not version:
        raise RuntimeError("关卡策划前必须先确认 PRD。")
    run = level_run_path(row, version)
    workspace = run / "workspace"
    output = workspace / "output"
    output.mkdir(parents=True, exist_ok=True)
    (workspace / "PRD.md").write_text(row["brief"], encoding="utf-8")
    design_library = configured_game_design_library()
    level_reference = None
    if design_library:
        level_reference = prepare_game_design_reference(
            design_library, f"{row['title']}\n{row['brief']}", workspace / "design-reference", "关卡设计",
        )
    base_version = previous_level_version(row, version)
    previous_plan = None
    if base_version:
        base_folder = root / "01_product" / "levels" / base_version
        shutil.copy2(base_folder / "LEVEL-DESIGN.md", workspace / "PREVIOUS-LEVEL-DESIGN.md")
        shutil.copy2(base_folder / "level-plan.json", workspace / "previous-level-plan.json")
        previous_plan = read_json(workspace / "previous-level-plan.json")
    task_id = f"{row['id']}:level:{version}"
    create_assignment(
        run / "level-assignment.json", task_id, "关卡策划 Agent",
        [f"已确认 PRD {version}", "项目设备与屏幕方向", "快速原型/完整制作模式",
         f"分类关卡资料库：{level_reference['category']}" if level_reference else "未配置分类关卡资料库",
         f"上一版关卡 {base_version}" if base_version else "无上一版关卡"],
        ["LEVEL-DESIGN.md", "level-plan.json", "level-change-plan.json", "level-reference-selection.json"],
        ["核心循环可落地", "关卡目标与失败条件明确", "难度递进可验证", "玩法变化避免重复",
         "首局获得感和前 3 关教学明确", "挑战与缓冲节奏有留存假设", "资料库引用与改造范围可追溯",
         "扩展版本保留已有内容", "新增 UI 与素材需求明确", "关卡参数和 QA 条件完整"],
    )
    set_job_status(row["id"], "level_design", f"关卡策划 Agent 正在依据 {version} 设计首版关卡与难度曲线。")
    schema = workspace / ".studio-schema.json"
    schema.write_text(json.dumps(SCHEMA), encoding="utf-8")
    mode = project_production_mode(row)
    prompt = (
        "你是休闲小游戏关卡策划 Agent。读取 ../PRD.md，输出可直接交给 UI 与开发的关卡方案。"
        "必须在当前 output 目录写 LEVEL-DESIGN.md、level-plan.json 和 level-change-plan.json。"
        "你的职责不是复述 PRD，而是在不擅自改变核心循环的前提下设计教学、练习、变化、挑战、缓冲和高潮，"
        "控制重复度、可解性、预期时长和难度曲线。standard 模式的关卡型游戏首版原则上设计至少 10 关；"
        "如果 PRD 明确是单局循环，则设计等价的 10 个难度场景或进程阶段；prototype 只保留验证核心乐趣的最小集合。"
        "LEVEL-DESIGN.md 要包含核心循环、完整关卡路线、关卡目标、胜负条件、教学步骤、难度变量、逐关配置、"
        "首局获得感、前 3 关教学闭环、新机制引入节奏、挑战与缓冲分布、数值边界、可解性分析、卡点风险、"
        "留存假设、异常/重开条件、后续再扩展 10 关的接口和 QA 验收清单。level-plan.json 格式为"
        "{\"schema\":1,\"mode\":\"prototype|standard\",\"levels\":[{\"id\":1,\"goal\":\"...\","
        "\"parameters\":{},\"mechanics\":[],\"expectedDurationSec\":60,\"difficulty\":1,"
        "\"tutorialSteps\":[],\"acceptance\":[]}],\"globalAcceptance\":[],\"futureExpansion\":{}}。"
        "level-change-plan.json 格式为 {\"schema\":1,\"baseVersion\":null|\"v0.1\","
        "\"changeType\":\"initial|extension|rebalance\",\"preservedLevelIds\":[],\"addedLevelIds\":[],"
        "\"modifiedLevelIds\":[],\"requiredUiChanges\":[{\"id\":\"...\",\"reason\":\"...\",\"scope\":\"new|modify\"}],"
        "\"requiredAssetChanges\":[],\"migrationNotes\":[]}。"
        "不得只写概念描述，所有首版关卡必须给出可实现、可测试的参数。"
        + ("读取 ../design-reference/library.json 及其 documents 中的全部资料。必须写 level-reference-selection.json，"
           "格式为 {\"category\":\"...\",\"documentsReviewed\":[\"...\"],"
           "\"adopted\":[{\"pattern\":\"...\",\"reason\":\"...\",\"adaptation\":\"...\"}],"
           "\"rejected\":[{\"pattern\":\"...\",\"reason\":\"...\"}],"
           "\"retentionHypotheses\":[{\"stage\":\"...\",\"hypothesis\":\"...\",\"metric\":\"...\"}]}。"
           "资料只能用于提炼教学、难度变量、节奏和风险，禁止复制第三方完整关卡数据。" if level_reference else
           "当前没有分类关卡资料库；仍须写 level-reference-selection.json，并将 documentsReviewed、adopted、rejected 设为空数组，明确说明采用通用关卡设计原则。")
        + ("检测到 ../previous-level-plan.json 和 ../PREVIOUS-LEVEL-DESIGN.md。必须把它们作为基线："
           "保留已有稳定关卡的 ID、参数和验收条件，只新增本轮要求的关卡或明确列出的调整；禁止从第 1 关重新设计。"
           "PRD 没有明确要求的新机制只能列为建议，不能直接写入实现关卡。" if base_version else
           "这是首版关卡设计，level-change-plan.json 必须标记 changeType=initial，并为未来按批次增加 10 关预留规则。")
        + f"当前制作模式为 {mode}；prototype 模式只规划验证核心循环所需的最小关卡集，standard 模式同时给出后续扩展规则。"
    )
    prompt, agent_timeout, agent_config = studio_agent_execution("level-designer", prompt, run)
    (run / "prompt.md").write_text(prompt, encoding="utf-8")
    codex = codex_executable()
    if not codex:
        raise RuntimeError("找不到 Codex CLI，请检查本机 PATH 和登录。")
    run_command(["git", "init", "-q"], workspace, run / "level.log", 30)
    run_command(
        studio_agent_args([codex, "-a", "never", "exec", "--sandbox", "workspace-write", "--json",
         "--output-schema", str(schema), "-o", str(output / "result.json"), "-"], agent_config),
        output, run / "level.log", agent_timeout, prompt=prompt.encode("utf-8"),
    )
    document = output / "LEVEL-DESIGN.md"
    plan = output / "level-plan.json"
    change_plan = output / "level-change-plan.json"
    reference_selection = output / "level-reference-selection.json"
    plan_data = read_json(plan)
    change_data = read_json(change_plan)
    reference_data = read_json(reference_selection)
    continuity_errors = level_continuity_errors(previous_plan, plan_data, change_data)
    reference_errors = []
    if not isinstance(reference_data, dict):
        reference_errors.append("缺少 level-reference-selection.json")
    elif level_reference and (
            reference_data.get("category") != level_reference["category"]
            or not reference_data.get("documentsReviewed")
            or not isinstance(reference_data.get("adopted"), list)
            or not isinstance(reference_data.get("rejected"), list)
            or not reference_data.get("retentionHypotheses")):
        reference_errors.append("未完整记录分类资料、取舍和留存假设")
    if not document.is_file() or continuity_errors or reference_errors:
        delivery_errors = ([] if document.is_file() else ["缺少 LEVEL-DESIGN.md"])
        delivery_errors.extend(continuity_errors)
        delivery_errors.extend(reference_errors)
        raise RuntimeError("关卡策划 Agent 交付无效：" + "；".join(delivery_errors))
    target = root / "01_product" / "levels" / version
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy2(document, target / document.name)
    shutil.copy2(plan, target / plan.name)
    shutil.copy2(change_plan, target / change_plan.name)
    shutil.copy2(reference_selection, target / reference_selection.name)
    set_job_status(row["id"], "main_review_level", "关卡策划 Agent 已交付，主 Agent 正在检查关卡可实现性与验收条件。")
    main_agent_review(run / "main-review-level.json", task_id, "关卡策划 Agent", [
        ("关卡设计说明存在", document.is_file(), "LEVEL-DESIGN.md"),
        ("结构化关卡配置存在", bool(plan_data.get("levels")), "level-plan.json"),
        ("首版关卡具有验收条件", all(level.get("acceptance") for level in plan_data.get("levels", [])), "level-plan.json"),
        ("关卡扩展保留已有内容", not continuity_errors, "level-change-plan.json"),
        ("同类关卡资料的采用与拒绝有记录", not reference_errors, "level-reference-selection.json"),
        ("首局、教学与留存假设可验证", bool(reference_data.get("retentionHypotheses")), "level-reference-selection.json#retentionHypotheses"),
        ("新增 UI 与素材影响已声明", isinstance(change_data.get("requiredUiChanges"), list)
         and isinstance(change_data.get("requiredAssetChanges"), list), "level-change-plan.json"),
    ], "关卡目标、变化、难度曲线、增量范围与验收条件齐全，可以进入后续制作。")
    write_development_mode(row, "graybox")
    if mode == "prototype":
        note = f"{version} 关卡方案已确认；正在进入纯灰盒开发，验证核心玩法和关卡。"
    else:
        note = f"{version} 关卡方案已确认；正在先进行纯灰盒开发与 QA，通过后再进入 UI 和素材制作。"
    set_job_status(row["id"], "queued", note)


def production_render_contract_complete(row, version):
    """Require the material review for projects that actually contain UI surface assets."""
    root = Path(row["root"])
    preliminary_manifest = read_json(root / "02_ui" / version / "required-assets.json")
    if not isinstance(preliminary_manifest, dict):
        return True
    if not ui_render_contract_targets(preliminary_manifest):
        return True
    production = root / "03_assets" / version / "production"
    reviewed_manifest = read_json(production / "required-assets.json")
    analysis = read_json(production / "nine-slice-analysis.json")
    return not render_contract_review_errors(
        preliminary_manifest, reviewed_manifest, analysis, delivery_folder=production,
    )


def approved_production_version(row):
    version = approved_ui_version(row)
    if not version:
        return None
    approval = read_json(production_run_path(row, version) / "approval.json") or {}
    return version if (approval.get("status") == "approved"
                       and production_render_contract_complete(row, version)) else None


def approved_level_version(row):
    """Return the level handoff approved for the current PRD, if complete."""
    version = current_prd_version(row)
    if not version:
        return None
    level_root = Path(row["root"]) / "01_product" / "levels" / version
    required = ("LEVEL-DESIGN.md", "level-plan.json", "level-change-plan.json")
    review = read_json(level_run_path(row, version) / "main-review-level.json") or {}
    if all((level_root / name).is_file() for name in required) and review.get("result") == "通过":
        return version
    return None


def missing_development_stage(row):
    """Return the first unfinished stage that must precede development."""
    if not approved_level_version(row):
        return "level_queued"
    if project_production_mode(row) == "prototype" or development_build_mode(row) == "graybox":
        return None
    if not approved_ui_version(row):
        return "ui_queued"
    if not approved_production_version(row):
        return "production_queued"
    return None


def require_development_inputs(row):
    missing = missing_development_stage(row)
    if missing == "level_queued":
        raise RuntimeError("必须先完成当前 PRD 对应的关卡设计并通过主 Agent 验收，不能直接进入 UI 或开发构建。")
    if missing == "ui_queued":
        raise RuntimeError("完整制作模式必须先完成并批准 UI，不能直接进入开发构建。")
    if missing == "production_queued":
        raise RuntimeError("完整制作模式必须先完成并批准美术、动画和音效交付，不能直接进入开发构建。")


def should_filter_production_assets(row, production_version, usage_entries):
    """Only apply a build's usage filter to the exact approved inputs it consumed."""
    if not isinstance(usage_entries, list):
        return False
    if not production_version or approved_production_version(row) != production_version:
        return False
    manifest = read_json(folders(row)[0] / "input-manifest.json") or {}
    return manifest.get("ui_version") == production_version


def set_job_status(job, status, note):
    with closing(connect()) as db, db:
        db.execute("UPDATE jobs SET status=?, note=? WHERE id=?", (status, note, job))
        db.execute("INSERT INTO events VALUES (?, ?, ?, ?)", (job, time.time(), status, note))
        refresh_project_archive(db, job)


def produce_ui(row):
    root = Path(row["root"])
    base_ui_version = approved_ui_version(row) or current_ui_version(row)
    version = next_ui_version(root)
    ui_folder = root / "02_ui" / version
    screens = ui_folder / "screens"
    run = ui_run_path(row, version)
    workspace = run / "reference-workspace"
    for directory in (screens, workspace):
        directory.mkdir(parents=True, exist_ok=True)
    current_reference = None
    if row["design"] and Path(row["design"]).is_file():
        source = Path(row["design"])
        current_reference = workspace / ("current-approved-ui" + source.suffix.lower())
        shutil.copy2(source, current_reference)
    level_version = current_prd_version(row)
    level_change_source = (root / "01_product" / "levels" / str(level_version) / "level-change-plan.json"
                           if level_version else None)
    if level_change_source and level_change_source.is_file():
        shutil.copy2(level_change_source, workspace / "level-change-plan.json")
    user_references = []
    for source in ui_reference_inputs(row, version):
        target = workspace / source.name
        shutil.copy2(source, target)
        user_references.append(target)
    task_feedback, reference_mode, reference_requirement = ui_task_request(row, version)
    task_id = f"{row['id']}:ui-reference:{version}"
    create_assignment(
        run / "reference-assignment.json", task_id, "UI 设计 Agent",
        ["已确认 PRD", "关卡增量计划", "用户设计方向", f"上一版 UI {base_ui_version}" if base_ui_version else "无上一版 UI"],
        ["ui-reference.png", "reference-brief.md", "ui-change-plan.json"],
        ["视觉方向适合目标小游戏", "地图视角支持核心玩法", "角色、玩法区和 HUD 层级合理",
         "已有页面与组件被明确复用", "只设计新增或升级内容", "可扩展为开始/游戏/胜负页面"],
    )
    set_job_status(row["id"], "ui_design", f"UI 设计 Agent 正在制作 {version} 首张参考图。")
    (workspace / "PRD.md").write_text(row["brief"], encoding="utf-8")
    schema = workspace / ".studio-schema.json"
    schema.write_text(json.dumps(SCHEMA), encoding="utf-8")
    profile_requirement = project_profile_instruction(row)
    prompt = (
        "你是资深休闲小游戏 UI 与场景设计师，懂跑酷、合成、整理、经营等小游戏的核心循环和移动端操作。"
        + profile_requirement +
        "读取 PRD.md，先分析玩法需要怎样的地图或场景：确定镜头视角、地图路径/棋盘结构、角色活动区、交互物件、HUD 安全区和弹窗层。"
        "地图场景必须服务真实玩法，不得只做装饰背景。使用 $imagegen 生成一张 430x850 竖屏 UI 参考图，保存为 ui-reference.png。"
        "这张图用于确认整个游戏的视觉基准，应优先表现核心游戏页面，包含代表性的场景、角色、玩法物件和 HUD，但不要一次生成多个页面拼图。"
        "将题材、画风、配色、描边、材质、视角、地图结构、网格/道路规则、角色比例、HUD 规范、安全区和后续页面复用规则写入 reference-brief.md。"
        "同时写 ui-change-plan.json，格式为 {\"schema\":1,\"baseUiVersion\":null|\"v0.1\","
        "\"mode\":\"initial|incremental|redesign\",\"reusedScreens\":[],\"modifiedScreens\":[],\"addedScreens\":[],"
        "\"reusedComponents\":[],\"modifiedComponents\":[],\"addedComponents\":[],\"requiredAssetChanges\":[],\"reason\":\"...\"}。"
        "必须使用内置 imagegen，不使用 Figma 或 Photoshop；文字尽量少且清晰，不要水印。"
        "如果收到 current-approved-ui 图片，它是当前版本基础；如果收到 user-reference 图片，它是用户本轮明确指定的设计依据。"
        "如果存在 current-approved-ui，默认必须选择 incremental：保持未受关卡变更影响的画风、布局、页面、组件 ID 和素材，"
        "只编辑 level-change-plan.json 的 requiredUiChanges 所涉及内容；只有用户本轮明确要求整体改版时才允许 redesign。"
        "如果存在 level-change-plan.json，逐项映射新增机制需要的新状态、控件和反馈；没有 UI 影响的新增关卡不得触发重画。"
        "在用户选择的参考维度内，user-reference 的优先级高于 current-approved-ui，禁止用旧版设计覆盖该参考要求。\n"
        f"本轮参考模式：{reference_mode}。{reference_requirement}\n"
        f"当前 UI 基线版本：{base_ui_version or '无'}。ui-change-plan.json 的 baseUiVersion 必须与此一致。\n"
        "只执行下面的本轮意见；不得从历史版本自行恢复已被本轮意见替代的数量、布局或组件。\n\n本轮用户意见：\n" + task_feedback
    )
    codex = codex_executable()
    if not codex:
        raise RuntimeError("找不到 Codex CLI，请检查本机 PATH 和登录。")
    run_command(["git", "init", "-q"], workspace, run / "reference.log", 30)
    image_args = [part for image in ([current_reference] if current_reference else []) + user_references
                  for part in ("-i", str(image))]
    prompt, agent_timeout, agent_config = studio_agent_execution("ui-designer", prompt, run)
    (run / "reference-prompt.md").write_text(prompt, encoding="utf-8")
    run_command(
        studio_agent_args([codex, "-a", "never", "exec", "--sandbox", "workspace-write", "--json",
         "--output-schema", schema.name, "-o", "result.json", *image_args, "-"], agent_config),
        workspace, run / "reference.log", agent_timeout, prompt=prompt.encode("utf-8"),
    )
    set_job_status(row["id"], "main_review_ui", f"主 Agent 正在验收 {version} UI 参考图和地图设计。")
    with closing(connect()) as db, db:
        publish_ui_reference(db, row, version)


def publish_ui_reference(db, row, version):
    root = Path(row["root"])
    base_ui_version = current_ui_version(row)
    ui_folder = root / "02_ui" / version
    screens = ui_folder / "screens"
    run = ui_run_path(row, version)
    workspace = run / "reference-workspace"
    task_id = f"{row['id']}:ui-reference:{version}"
    reference = workspace / "ui-reference.png"
    brief = workspace / "reference-brief.md"
    ui_change_plan = workspace / "ui-change-plan.json"
    ui_change_data = read_json(ui_change_plan)
    if (not reference.is_file() or not brief.is_file() or not isinstance(ui_change_data, dict)
            or ui_change_data.get("mode") not in ("initial", "incremental", "redesign")):
        raise RuntimeError("UI 设计 Agent 缺少参考图、设计说明或有效的 UI 增量计划。")
    if base_ui_version and ui_change_data.get("mode") == "initial":
        raise RuntimeError("已有 UI 基线时不能把本轮设计标记为首版。")
    if ui_change_data.get("baseUiVersion") != base_ui_version:
        raise RuntimeError("UI 增量计划的 baseUiVersion 与实际基线不一致。")
    try:
        with Image.open(reference, formats=("PNG",)) as source:
            source.verify()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as error:
        raise RuntimeError("UI 参考图不是可读取的 PNG。") from error
    screens.mkdir(parents=True, exist_ok=True)
    shutil.copy2(reference, screens / "ui-reference.png")
    shutil.copy2(brief, ui_folder / "reference-brief.md")
    shutil.copy2(ui_change_plan, ui_folder / "ui-change-plan.json")
    shutil.copy2(run / "reference-assignment.json", ui_folder / "reference-assignment.json")
    main_agent_review(ui_folder / "reference-main-review.json", task_id, "UI 设计 Agent", [
        ("UI 参考图存在", reference.is_file(), "ui-reference.png"),
        ("视觉与地图设计说明存在", brief.is_file(), "reference-brief.md"),
        ("UI 增量范围已声明", ui_change_plan.is_file(), "ui-change-plan.json"),
        ("已有 UI 未被当作首版重做", not base_ui_version or ui_change_data.get("mode") != "initial", "ui-change-plan.json"),
        ("参考图可作为后续页面基准", reference.stat().st_size > 10_000, "ui-reference.png"),
    ], f"{version} UI 参考图、地图方向和视觉规范齐全，可以提交用户确认。")
    note = f"{version} UI 参考图已通过主 Agent 验收，等待你确认视觉和地图方向。"
    db.execute("UPDATE jobs SET status='ui_reference_review', note=?, design=? WHERE id=?",
               (note, str(screens / "ui-reference.png"), row["id"]))
    db.execute("INSERT INTO events VALUES (?,?,?,?)", (row["id"], time.time(), "ui_reference_review", note))
    refresh_project_archive(db, row["id"])
    updated = db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone()
    save_project(updated)


def produce_ui_pages(row):
    root = Path(row["root"])
    version = current_ui_version(row)
    if not version:
        raise RuntimeError("缺少已确认的 UI 参考图版本。")
    ui_folder = root / "02_ui" / version
    screens = ui_folder / "screens"
    assets = ui_folder / "assets"
    run = ui_run_path(row, version)
    workspace = run / "pages-workspace"
    ui_change_data = read_json(ui_folder / "ui-change-plan.json") or {}
    base_ui_version = ui_change_data.get("baseUiVersion")
    base_ui_folder = root / "02_ui" / str(base_ui_version) if base_ui_version else None
    resume = bool((read_json(run / "resume.json") or {}).get("reuseGeneratedPages"))
    for directory in (screens, assets, workspace):
        directory.mkdir(parents=True, exist_ok=True)
    if base_ui_folder and base_ui_folder.is_dir() and ui_change_data.get("mode") == "incremental":
        base_screens = base_ui_folder / "screens"
        if base_screens.is_dir():
            shutil.copytree(base_screens, workspace / "screens", dirs_exist_ok=True)
        if (base_ui_folder / "assets").is_dir():
            shutil.copytree(base_ui_folder / "assets", workspace / "assets", dirs_exist_ok=True)
        for name in ("page-map.md", "asset-plan.md", "required-assets.json", "handoff.md"):
            source = base_ui_folder / name
            if source.is_file():
                target = workspace / "base-ui" / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
    ui_task_id = f"{row['id']}:ui-pages:{version}"
    create_assignment(
        run / "pages-assignment.json", ui_task_id, "UI 设计 Agent",
        ["PRD.md", "level-change-plan.json", "ui-change-plan.json", f"用户已确认的 {version} UI 参考图",
         "参考图设计说明", f"上一版 UI {base_ui_version}" if base_ui_version else "无上一版 UI", "用户本轮意见"],
        ["screens/start.png", "screens/level-select.png", "screens/gameplay.png", "screens/result-win.png", "screens/result-lose.png", "page-map.md", "asset-plan.md", "required-assets.json", "handoff.md", "assets/"],
        ["所有页面沿用参考图视觉语言", "未受影响的页面和组件原样复用", "只设计新增或升级内容",
         "地图与玩法区域符合 PRD", "真正的游戏首页、选关页、游戏页和胜负状态完整", "操作区与 HUD 不遮挡玩法",
         "PRD 素材全集已逐项展开", "独立素材可交给 Cocos"],
    )
    status_note = (f"UI 设计 Agent 正在复用 {version} 已生成页面，继续拆解并导出素材。" if resume
                   else f"UI 设计 Agent 正在依据 {version} 参考图扩展完整页面。")
    set_job_status(row["id"], "ui_pages_design", status_note)
    (workspace / "PRD.md").write_text(row["brief"], encoding="utf-8")
    for source in (root / "01_product" / "levels" / str(current_prd_version(row)) / "level-change-plan.json",
                   ui_folder / "ui-change-plan.json"):
        if source.is_file():
            shutil.copy2(source, workspace / source.name)
    reference = Path(row["design"])
    shutil.copy2(reference, workspace / "ui-reference.png")
    user_references = []
    for source in ui_reference_inputs(row, version):
        target = workspace / source.name
        shutil.copy2(source, target)
        user_references.append(target)
    task_feedback, reference_mode, reference_requirement = ui_task_request(row, version)
    if (ui_folder / "reference-brief.md").is_file():
        shutil.copy2(ui_folder / "reference-brief.md", workspace / "reference-brief.md")
    schema = workspace / ".studio-schema.json"
    schema.write_text(json.dumps(SCHEMA), encoding="utf-8")
    (workspace / ".studio-result.json").unlink(missing_ok=True)
    workflow_instruction = (
        "screens/ 中已经有本轮生成完成的 start.png、level-select.png、gameplay.png、result-win.png 和 result-lose.png。"
        "禁止重新调用 imagegen 或重画页面；直接检查并复用这五张图，从 $analyze-game-ui-assets 开始，"
        "再使用 $extract-game-ui-assets 完成素材拆解、导出和交接文档。" if resume else
        "必须依次使用 $imagegen、$analyze-game-ui-assets、$extract-game-ui-assets 完成任务。"
    )
    profile_requirement = project_profile_instruction(row)
    prompt = (
        "你是懂休闲小游戏玩法、关卡与场景构图的 UI 设计 Agent。" + workflow_instruction +
        profile_requirement +
        "不使用 Figma 或 Photoshop。\n"
        "先读取 PRD.md、ui-reference.png 和 reference-brief.md。参考图已经由用户确认，禁止改变画风、视角、角色身份、地图结构和 HUD 语言。"
        "再读取 level-change-plan.json 和 ui-change-plan.json。若 mode=incremental，workspace/screens 与 workspace/assets 中已有上一版文件；"
        "这些文件是复用基线，只修改 modifiedScreens、addedScreens、modifiedComponents、addedComponents 和 requiredAssetChanges 指定范围，"
        "未列入变更计划的页面、组件、素材文件名和像素内容必须保持不变，禁止重新生成整套 UI。"
        "先根据玩法定义地图/场景层级：远景、玩法地面、道路或棋盘边界、交互物件、角色活动区、HUD 安全区和弹窗层；"
        "地图必须支持真实玩法路线，不得只画漂亮背景。然后使用 imagegen 生成同一 430x850 竖屏规格的五张页面："
        "screens/start.png、screens/level-select.png、screens/gameplay.png、screens/result-win.png、screens/result-lose.png。"
        "五张图必须像同一个游戏。start.png 的固定语义是游戏首页/主菜单，不是开局原图观察页：必须有游戏标题或品牌、"
        "明确的开始/继续主按钮，并可提供选关、设置或音效入口；禁止出现正在运行的倒计时、拼图棋盘、局内 HUD、"
        "胜负弹窗或整排局内工具。开局原图观察属于 gameplay 的前置状态，不得替代首页。gameplay.png 必须能执行核心操作，"
        "胜负页清楚展示不同结果和下一步入口。这个页面语义合同优先于旧版 page-map、旧 start.png 和增量复用限制；"
        "如果旧 start.png 不符合首页语义，必须将它列入 modifiedScreens 并只修正该页，不能因沿用旧版而保留错误。"
        "level-select.png 的固定语义是选关页：首页的选择关卡按钮必须能进入该页；页面必须有返回首页入口、"
        "至少 10 个稳定关卡编号，并明确表现当前关卡、已解锁可选关卡和未解锁关卡。选关页不得出现运行中的倒计时或局内四工具栏。"
        "将页面、状态、场景层级和共用组件关系写入 page-map.md。图中文字尽量少且清晰，不要水印。\n"
        "然后按 analyze-game-ui-assets 输出完整的美术与 Cocos 交付清单到 asset-plan.md；"
        "素材清单必须同时覆盖 PRD 明确要求的完整玩法集合、UI 当前可见素材、以及状态和复用规则，不能只按截图中露出的对象统计。"
        "把机器可验收的逐项合同写入 required-assets.json，格式为 "
        "{\"schema\":1,\"assets\":[{\"id\":\"stable_english_id\",\"filename\":\"stable_english_id.png\","
        "\"delivery\":\"file|code|reuse\",\"source\":\"prd|ui|both\",\"required\":true,"
        "\"mustUse\":true|false,\"renderMode\":\"sprite|nine-slice\",\"nineSlice\":null,\"notes\":\"...\"}]}。"
        "按钮、标题底板、面板、进度槽、卡片、边框等可拉伸 ui_* 素材必须使用 renderMode=nine-slice，"
        "并把 nineSlice 写成包含 left、right、top、bottom 四个正整数的保护区；普通独立图使用 sprite 和 null。"
        "凡 PRD 出现类别、数量或编号范围，必须展开为每个独立 ID；禁止写 1..9、1-9、若干种或只列 UI 可见样本。"
        "程序绘制内容用 delivery=code；共用现有文件的逻辑项用 delivery=reuse；其余必交 PNG 用 delivery=file。"
        "按 extract-game-ui-assets 将可见且完整的独立素材导出到 assets/，并将三阶段交接表写到 handoff.md。"
        "素材必须使用稳定英文 ID 和 PNG；需要透明的角色、道具、图标检查真实 alpha。"
        "遮挡、污染或无法可靠提取的内容标 needs-repair，不能冒充原像素提取；"
        "动态数字和普通可变文本标 code，不烘焙成图片；但品牌 Logo、手绘标题、立体描边字、弧形字、"
        "带插画底座的标题以及胜负页装饰字必须 delivery=file、renderMode=sprite、mustUse=true，"
        "导出完整透明 PNG，禁止改用系统字体或普通 Label。重复对象只导出一份并记录 reuse。"
        "原始参考图保留不改。最终检查五张页面图、page-map.md、asset-plan.md、required-assets.json、handoff.md 和 assets/ 的实际文件，"
        "再按 schema 概述设计方向、页面状态、已提取数量、待补绘项和未验证范围。\n\n"
        "如有 user-reference 图片，它是用户本轮明确指定的设计依据；在所选参考维度内优先级高于旧版 UI。\n"
        f"本轮参考模式：{reference_mode}。{reference_requirement}\n"
        "只执行下面的本轮意见，不得让历史返工要求覆盖本轮要求。\n"
        "用户本轮意见：\n" + task_feedback
    )
    run_command(["git", "init", "-q"], workspace, run / "codex.log", 30)
    codex = codex_executable()
    if not codex:
        raise RuntimeError("找不到 Codex CLI，请检查本机 PATH 和登录。")
    image_args = [part for image in [workspace / "ui-reference.png", *user_references]
                  for part in ("-i", str(image))]
    prompt, agent_timeout, agent_config = studio_agent_execution("ui-designer", prompt, run)
    (run / "prompt.md").write_text(prompt, encoding="utf-8")
    run_command(
        studio_agent_args([codex, "-a", "never", "exec", "--sandbox", "workspace-write", "--json",
         "--output-schema", schema.name, "-o", ".studio-result.json", *image_args, "-"], agent_config),
        workspace, run / "codex.log", agent_timeout, prompt=prompt.encode("utf-8"),
    )
    generated_screens = workspace / "screens"
    required_screens = [generated_screens / name for name in ("start.png", "level-select.png", "gameplay.png", "result-win.png", "result-lose.png")]
    plan = workspace / "asset-plan.md"
    required_assets = workspace / "required-assets.json"
    handoff = workspace / "handoff.md"
    page_map = workspace / "page-map.md"
    missing = [path.name for path in (*required_screens, page_map, plan, required_assets, handoff) if not path.is_file()]
    if missing:
        raise RuntimeError("UI Agent 缺少交付物：" + "、".join(missing))
    required_manifest = read_json(required_assets)
    manifest_errors = required_asset_manifest_errors(required_manifest)
    if manifest_errors:
        raise RuntimeError("UI Agent 素材合同无效：" + "；".join(manifest_errors))
    semantic_review = review_ui_page_semantics(generated_screens, page_map, run, workspace)
    if not semantic_review["passed"]:
        defects = "；".join(semantic_review["defects"]) or semantic_review.get("summary", "页面职责不清")
        raise RuntimeError("UI 页面语义验收未通过：" + defects)
    for source in required_screens:
        shutil.copy2(source, screens / source.name)
    shutil.copy2(page_map, ui_folder / "page-map.md")
    shutil.copy2(plan, ui_folder / "asset-plan.md")
    shutil.copy2(required_assets, ui_folder / "required-assets.json")
    shutil.copy2(handoff, ui_folder / "handoff.md")
    shutil.copy2(run / "ui-page-review.json", ui_folder / "ui-page-review.json")
    generated_assets = workspace / "assets"
    if generated_assets.is_dir():
        shutil.copytree(generated_assets, assets, dirs_exist_ok=True)
    result = json.loads((workspace / ".studio-result.json").read_text(encoding="utf-8"))
    write_json(run / "result.json", {
        "schema": 1, "version": version, "phase": "pages", "completed_at": now_iso(),
        "agent": "UI 设计 Agent", **result,
    })
    set_job_status(row["id"], "main_review_ui", f"主 Agent 正在验收 {version} 完整 UI 页面。")
    shutil.copy2(run / "pages-assignment.json", ui_folder / "pages-assignment.json")
    main_agent_review(ui_folder / "main-review.json", ui_task_id, "UI 设计 Agent", [
        ("首页、选关、游戏和胜负页面完整", all(path.is_file() for path in required_screens), "screens/"),
        ("首页、选关页、游戏页和胜负页视觉语义正确", semantic_review["passed"], "ui-page-review.json"),
        ("地图和页面关系说明存在", page_map.is_file(), "page-map.md"),
        ("素材拆解清单存在", plan.is_file(), "asset-plan.md"),
        ("PRD 与 UI 素材全集已逐项展开", not manifest_errors, "required-assets.json"),
        ("交接表存在", handoff.is_file(), "handoff.md"),
        ("至少交付一个独立素材", has_files(assets), "assets/"),
    ], f"{version} 完整 UI 页面、地图说明、素材计划和交接证据齐全，可以提交用户确认。")
    shutil.copy2(ui_folder / "main-review.json", run / "main-review.json")
    note = f"{version} 首页、选关页、游戏页和胜负页面已完成并通过主 Agent 验收，等待你确认。"
    with closing(connect()) as db, db:
        db.execute("UPDATE jobs SET status='ui_review', note=?, design=? WHERE id=?",
                   (note, str(screens / "gameplay.png"), row["id"]))
        db.execute("INSERT INTO events VALUES (?,?,?,?)", (row["id"], time.time(), "ui_review", note))
        refresh_project_archive(db, row["id"])
        updated = db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone()
    (run / "resume.json").unlink(missing_ok=True)
    save_project(updated)


def art_png_errors(manifest, folder):
    errors = []
    for filename in required_asset_files(manifest):
        path = folder / filename
        if not path.is_file():
            continue
        try:
            with Image.open(path, formats=("PNG",)) as source:
                source.verify()
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
            errors.append(f"{filename} 不是可读取的 PNG")
    return errors


def publish_art_delivery(art_target, art_output, manifest, render_analysis_path, *,
                         preliminary_manifest, baseline=None, replaceable_files=None,
                         retry_targets=None, backup_dir=None):
    """Validate the complete candidate before touching formal artwork."""
    previous_delivery = read_json(art_target / "required-assets.json")
    delivery = read_json(art_output / "required-assets.json") or previous_delivery
    art_target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".art-delivery-", dir=art_target.parent) as temporary:
        staged = Path(temporary)
        for source in (art_target, baseline):
            if source is not None and source.is_dir():
                shutil.copytree(source, staged, dirs_exist_ok=True)
        assets = art_output / "assets"
        selected = []
        for item in manifest.get("assets", []):
            if not isinstance(item, dict) or item.get("delivery") != "file":
                continue
            filename = item["filename"]
            candidate = assets / filename
            if not candidate.is_file():
                continue
            destination = staged / filename
            if (replaceable_files is not None and destination.is_file()
                    and filename not in replaceable_files):
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(candidate, destination)
            selected.append(filename)

        resolved = apply_art_source_dimensions(manifest, delivery, staged)
        contract_errors = render_contract_review_errors(
            preliminary_manifest, resolved, read_json(render_analysis_path), delivery_folder=staged,
        )
        if contract_errors:
            raise ArtDeliveryValidationError("美术交付与已批准的 UI 合同冲突：" + "；".join(contract_errors))
        missing = missing_required_assets(resolved, staged)
        if missing:
            raise ArtDeliveryValidationError("美术交付缺少素材合同中的文件：" + "、".join(missing))
        file_errors = art_png_errors(resolved, staged) + required_asset_file_errors(resolved, staged)
        if file_errors:
            raise ArtDeliveryValidationError("美术交付未达到素材合同：" + "；".join(file_errors))
        visual_errors = cached_required_asset_visual_errors(resolved, staged)
        if visual_errors:
            raise ArtDeliveryValidationError("美术交付未通过透明图检查：" + "；".join(visual_errors))

        job_id = getattr(TASK_CONTEXT, "job_id", None)
        if job_id and task_cancelled(job_id):
            raise TaskCancelled("任务已由用户手动停止。")
        if backup_dir is not None:
            for filename in selected:
                original = art_target / filename
                backup = backup_dir / filename
                if original.is_file() and filename in (retry_targets or ()) and not backup.exists():
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(original, backup)
        for name in ("art-report.md", "art-requirements.json", "repair-targets.json"):
            source = art_output / name
            if source.is_file() and (name != "repair-targets.json" or retry_targets is not None):
                shutil.copy2(source, staged / name)
        shutil.copy2(render_analysis_path, staged / "nine-slice-analysis.json")
        # Publish the contract after the verified artwork and reports.
        (staged / "required-assets.json").unlink(missing_ok=True)
        for source in staged.rglob("*"):
            if not source.is_file():
                continue
            destination = art_target / source.relative_to(staged)
            if destination.is_file() and destination.read_bytes() == source.read_bytes():
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            source.replace(destination)
        write_json(art_target / "required-assets.json", resolved)
    return resolved


def art_delivery_input_signature(input_dir):
    files = [input_dir / name for name in ("PRD.md", "required-assets.json", "nine-slice-analysis.json",
                                          "asset-plan.md", "handoff.md", "page-map.md", "reference-brief.md")]
    for name in ("screens", "ui-assets", "current-art"):
        files.extend(path for path in (input_dir / name).rglob("*") if path.is_file())
    records = [file_record(input_dir, path, "art_input") for path in sorted(files) if path.is_file()]
    return hashlib.sha256(json.dumps(records, sort_keys=True).encode("utf-8")).hexdigest()


def produce_assets(row):
    root = Path(row["root"])
    version = approved_ui_version(row)
    if not version:
        raise RuntimeError("素材制作前必须先批准 UI 版本。")
    ui_folder = root / "02_ui" / version
    run = production_run_path(row, version)
    workspace = run / "workspace"
    input_dir = workspace / "input"
    contract_review_output = workspace / "contract-review-output"
    art_output = workspace / "art-output"
    asset_qa_output = workspace / "asset-qa-output"
    motion_output = workspace / "motion-output"
    audio_output = workspace / "audio-output"
    for directory in (input_dir, contract_review_output, art_output, asset_qa_output, motion_output, audio_output):
        directory.mkdir(parents=True, exist_ok=True)
    asset_qa_only_request_path = run / "ui-asset-qa-request.json"
    asset_qa_only_request = read_json(asset_qa_only_request_path)
    retry_request, retry_archive = latest_production_retry_request(run)
    production_retry_feedback = str(retry_request.get("feedback", "")).strip()
    if isinstance(asset_qa_only_request, dict):
        # A QA-only backfill must inspect the current formal package, not replay
        # an older production-rework request and redraw unrelated artwork.
        retry_request, retry_archive, production_retry_feedback = {}, None, ""
    if production_retry_feedback:
        write_json(input_dir / "retry-request.json", retry_request)
        validation = (root / "06_cocos" / "game" / "build-validation"
                      / f"build-{row['attempt']:03d}")
        evidence = input_dir / "retry-evidence"
        for name in ("VALIDATION.md", "visual-check.json", "start-comparison.png",
                     "gameplay-comparison.png"):
            source = validation / name
            if source.is_file():
                evidence.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, evidence / name)
        ui_asset_qa_evidence = root / "03_assets" / version / "qa"
        if ui_asset_qa_evidence.is_dir():
            shutil.copytree(
                ui_asset_qa_evidence,
                evidence / "ui-asset-qa",
                dirs_exist_ok=True,
            )
    (input_dir / "PRD.md").write_text(row["brief"], encoding="utf-8")
    if not (MOTION_KNOWLEDGE / "patterns.json").is_file():
        raise RuntimeError("缺少动画 Agent 动效知识库。")
    shutil.copytree(MOTION_KNOWLEDGE, input_dir / "motion-knowledge", dirs_exist_ok=True)
    design_library = configured_game_design_library()
    motion_library_reference = None
    if design_library:
        motion_library_reference = prepare_game_design_reference(
            design_library, f"{row['title']}\n{row['brief']}", input_dir / "motion-design-library", "动效",
        )
    project_motion_references = root / "04_motion" / version / "references"
    if project_motion_references.is_dir():
        shutil.copytree(
            project_motion_references,
            input_dir / "user-motion-reference",
            dirs_exist_ok=True,
        )
    audio_sources = read_json(DEFAULT_AUDIO_KIT / "sources.json")
    if (not isinstance(audio_sources, dict)
            or set(audio_sources.get("tracks", {})) != DEFAULT_AUDIO_TRACKS
            or any(not (DEFAULT_AUDIO_KIT / name).is_file() for name in DEFAULT_AUDIO_TRACKS)):
        raise RuntimeError("默认 CC0 音效库不完整，必须包含约定的 8 个音频及 sources.json。")
    shutil.copytree(DEFAULT_AUDIO_KIT, input_dir / "audio-kit", dirs_exist_ok=True)
    reference_audio_library = configured_reference_audio_library()
    if reference_audio_library:
        reference_docs = input_dir / "audio-reference-library"
        reference_docs.mkdir(parents=True, exist_ok=True)
        for name in ("README.md", "音效逐条说明.md", "来源索引.md", "压缩包音效总索引.md"):
            source = reference_audio_library / name
            if source.is_file():
                shutil.copy2(source, reference_docs / name)
        audio_files = [
            path for path in (reference_audio_library / "音频").rglob("*")
            if path.is_file() and path.suffix.lower() in AUDIO_SUFFIXES
        ]
        write_json(reference_docs / "library.json", {
            "schema": 1,
            "root": str(reference_audio_library),
            "audioDirectory": str(reference_audio_library / "音频"),
            "audioCount": len(audio_files),
            "policy": (
                "只读检索；只把最终选中的少量母版复制到 audio-output/library-sources；"
                "来源或授权不清晰时不得使用，改用内置 CC0 音效。"
            ),
        })
    for source in (ui_folder / "asset-plan.md", ui_folder / "required-assets.json",
                   ui_folder / "handoff.md", ui_folder / "page-map.md"):
        if source.is_file():
            shutil.copy2(source, input_dir / source.name)
    if (ui_folder / "screens").is_dir():
        shutil.copytree(ui_folder / "screens", input_dir / "screens", dirs_exist_ok=True)
    if (ui_folder / "assets").is_dir():
        shutil.copytree(ui_folder / "assets", input_dir / "ui-assets", dirs_exist_ok=True)
    existing_art = root / "03_assets" / version / "production"
    if existing_art.is_dir():
        current_art = input_dir / "current-art"
        # A production retry reuses its workspace. Refresh the snapshot every
        # time so an accepted repair cannot be shadowed by a stale prior copy.
        for path in existing_art.rglob("*"):
            if path.is_file() and path.suffix.lower() in DEVELOPMENT_ART_SUFFIXES:
                destination = current_art / path.relative_to(existing_art)
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, destination)
    preview = Path(row["design"])
    if preview.is_file():
        shutil.copy2(preview, input_dir / ("approved-ui" + preview.suffix.lower()))
    schema = workspace / ".studio-schema.json"
    schema.write_text(json.dumps(SCHEMA), encoding="utf-8")
    codex = codex_executable()
    if not codex:
        raise RuntimeError("找不到 Codex CLI，请检查本机 PATH 和登录。")
    run_command(["git", "init", "-q"], workspace, run / "art.log", 30)

    required_assets_path = input_dir / "required-assets.json"
    required_manifest = read_json(required_assets_path)
    # The approved UI manifest owns the current release scope. Surface-name
    # heuristics must not invalidate it and accidentally expand future roadmap
    # levels into this build before the visual nine-slice review runs.
    manifest_errors = required_asset_manifest_errors(
        required_manifest, enforce_surface_heuristics=False,
    ) if required_manifest else ["缺少素材合同"]
    if manifest_errors:
        inventory_output = workspace / "inventory-output"
        inventory_output.mkdir(parents=True, exist_ok=True)
        generated_manifest = inventory_output / "required-assets.json"
        cached_manifest = read_json(generated_manifest)
        cached_errors = required_asset_manifest_errors(
            cached_manifest, enforce_surface_heuristics=False,
        ) if cached_manifest else ["缺少缓存素材合同"]
        inventory_prompt = (
            "你是主 Agent 的素材需求分析员。读取 ../input/PRD.md、../input/asset-plan.md 和 ../input/handoff.md，"
            "使用 $analyze-game-ui-assets 建立完整素材合同。必须同时覆盖 PRD 玩法全集、UI 可见对象和所有状态/复用规则，"
            "不能把当前截图里出现的样本当成全部需求。凡类别、编号或数量范围都逐项展开，禁止 1..9、1-9、若干种等范围写法。"
            "仅写 required-assets.json，格式为 {\"schema\":1,\"assets\":[{\"id\":\"stable_english_id\","
            "\"filename\":\"stable_english_id.png\",\"delivery\":\"file|code|reuse\","
            "\"source\":\"prd|ui|both\",\"required\":true,\"renderMode\":\"sprite|nine-slice\","
            "\"nineSlice\":null,\"notes\":\"...\"}]}。"
            "可拉伸 ui_* 底板必须标 nine-slice 并提供 left/right/top/bottom 四边保护区。"
            "delivery=file 的项目必须有同名独立 PNG；动态数字和普通可变文本/状态用 code；共用现有文件用 reuse。"
            "品牌 Logo、手绘标题、立体描边字、弧形字和结果页装饰字不是普通文本，必须逐项列为"
            " delivery=file、renderMode=sprite、nineSlice=null、mustUse=true 的透明 PNG。"
        )
        if cached_errors:
            inventory_prompt, art_timeout, agent_config = studio_agent_execution("art-designer", inventory_prompt, run)
            (run / "inventory-prompt.md").write_text(inventory_prompt, encoding="utf-8")
            run_command(
                studio_agent_args([codex, "-a", "never", "exec", "--sandbox", "workspace-write", "--json",
                 "--output-schema", str(schema), "-o", str(inventory_output / "result.json"), "-"], agent_config),
                inventory_output, run / "inventory.log", art_timeout, prompt=inventory_prompt.encode("utf-8"),
            )
            required_manifest = read_json(generated_manifest)
        else:
            required_manifest = cached_manifest
        # UI surface names are only candidates. The following visual review is
        # authoritative for sprite vs nine-slice and must run before enforcing
        # render-mode details.
        manifest_errors = required_asset_manifest_errors(
            required_manifest, enforce_surface_heuristics=False,
        )
        if manifest_errors:
            raise RuntimeError("主 Agent 无法建立有效素材合同：" + "；".join(manifest_errors))
        shutil.copy2(generated_manifest, required_assets_path)

    preliminary_manifest = required_manifest
    required_review_screens = [
        input_dir / "screens" / name
        for name in ("start.png", "level-select.png", "gameplay.png", "result-win.png", "result-lose.png")
    ]
    missing_review_screens = [path.name for path in required_review_screens if not path.is_file()]
    if missing_review_screens:
        raise RuntimeError("素材 Agent 九宫格分析缺少批准 UI 页面：" + "、".join(missing_review_screens))
    set_job_status(row["id"], "art_design", f"美术 Agent 正在逐页分析 {version} UI 的九宫格与普通 Sprite 合同。")
    render_contract_prompt = (
        "你是美术素材 Agent 的 UI 渲染合同审查员。必须使用 $analyze-game-ui-assets，逐张实际查看 "
        "../input/screens/start.png、level-select.png、gameplay.png、result-win.png、result-lose.png，"
        "并读取 ../input/page-map.md、asset-plan.md、handoff.md、required-assets.json 和可用的 ui-assets/。"
        "不能只根据素材 ID 中是否含 button、panel、card、frame 等单词判断九宫格。"
        "对每个 delivery=file 且 id 以 ui_ 或 modal_ 开头的素材，结合它在不同页面的实际用途、显示宽高变化、"
        "拉伸方向、圆角/描边/高光/阴影保护区、中央纹理是否可重复，以及是否包含方向性纹理、插画、文字或不可拉伸装饰，"
        "决定 renderMode=sprite 或 nine-slice。固定尺寸、复杂插画、方向性纹理、中心不可拉伸的素材必须保持 sprite；"
        "需要跨尺寸复用且中央区域安全的按钮底板、标题底板、面板、进度槽和边框才使用 nine-slice。"
        "不得编造保护区：优先依据现有独立 PNG 的实际像素和 UI 视觉边角；无法确认时保守使用 sprite，并在 reason 说明。"
        "输出 required-assets.json：保留原合同全部素材的 id、filename、delivery、source、required、dimensions 和顺序，"
        "不得新增、删除、改名或缩减清单；只允许修订 renderMode、nineSlice 和补充 notes。"
        "同时输出 nine-slice-analysis.json，格式为 "
        "{\"schema\":1,\"reviewedPages\":[\"start.png\",\"level-select.png\",\"gameplay.png\",\"result-win.png\",\"result-lose.png\"],"
        "\"decisions\":[{\"assetId\":\"ui_x\",\"usageScreens\":[\"start.png\"],"
        "\"renderMode\":\"sprite|nine-slice\",\"stretchAxes\":\"none|horizontal|vertical|both\","
        "\"centerStretchSafe\":true,\"protectedRegions\":[\"圆角\",\"描边\"],"
        "\"nineSlice\":null,\"reason\":\"基于页面用途和实际像素的判定\"}]}。"
        "nine-slice 项的 nineSlice 必须与 required-assets.json 完全一致，并含 left/right/top/bottom 四个正整数；"
        "sprite 项的 nineSlice 必须为 null。所有输出写入当前目录。"
    )
    reviewed_contract_path = contract_review_output / "required-assets.json"
    render_analysis_path = contract_review_output / "nine-slice-analysis.json"
    reviewed_manifest = read_json(reviewed_contract_path)
    render_analysis = read_json(render_analysis_path)
    render_contract_errors = render_contract_review_errors(
        preliminary_manifest, reviewed_manifest, render_analysis,
    )
    if render_contract_errors:
        render_contract_prompt, art_timeout, agent_config = studio_agent_execution("art-designer", render_contract_prompt, run)
        (run / "render-contract-prompt.md").write_text(render_contract_prompt, encoding="utf-8")
        run_command(
            studio_agent_args([codex, "-a", "never", "exec", "--sandbox", "workspace-write", "--json",
             "--output-schema", str(schema), "-o", str(contract_review_output / "result.json"), "-"], agent_config),
            contract_review_output, run / "render-contract.log", art_timeout,
            prompt=render_contract_prompt.encode("utf-8"),
        )
        reviewed_manifest = read_json(reviewed_contract_path)
        render_analysis = read_json(render_analysis_path)
        render_contract_errors = render_contract_review_errors(
            preliminary_manifest, reviewed_manifest, render_analysis,
        )
    if render_contract_errors:
        raise RuntimeError("素材 Agent 九宫格分析未通过：" + "；".join(render_contract_errors))
    required_manifest = reviewed_manifest
    shutil.copy2(reviewed_contract_path, required_assets_path)
    shutil.copy2(render_analysis_path, input_dir / "nine-slice-analysis.json")
    shutil.copy2(render_analysis_path, run / "nine-slice-analysis.json")

    art_target = root / "03_assets" / version / "production"
    art_dimensions_path = art_output / "required-assets.json"
    existing_delivery = read_json(art_dimensions_path) or read_json(art_target / "required-assets.json")
    existing_manifest = apply_art_source_dimensions(required_manifest, existing_delivery, art_target)
    existing_art_requirements = read_json(art_target / "art-requirements.json")
    existing_file_errors = (
        art_png_errors(existing_manifest, art_target) + required_asset_file_errors(existing_manifest, art_target)
        if art_target.is_dir() else []
    )
    existing_visual_errors = (
        cached_required_asset_visual_errors(existing_manifest, art_target)
        if art_target.is_dir() else []
    )
    write_json(input_dir / "asset-validation-errors.json", {
        "schema": 1,
        "dimensionAndFormatErrors": existing_file_errors,
        "visualErrors": existing_visual_errors,
    })
    reuse_existing_art = (
        not production_retry_feedback
        and
        isinstance(existing_art_requirements, dict)
        and isinstance(existing_art_requirements.get("required"), bool)
        and (art_target / "art-report.md").is_file()
        and not missing_required_assets(required_manifest, art_target)
        and not existing_file_errors
        and not existing_visual_errors
    )
    cached_retry_plan = read_json(art_output / "repair-targets.json")
    retry_cache = read_json(art_output / "repair-cache.json")
    requested_qa_fingerprint = str(retry_request.get("qaFingerprint", "")).strip()
    cached_qa_fingerprint = str((retry_cache or {}).get("qaFingerprint", "")).strip()
    same_qa_repair_generation = bool(
        requested_qa_fingerprint
        and requested_qa_fingerprint == cached_qa_fingerprint
    )
    requested_retry_targets = retry_request.get("repairTargets", [])
    requested_retry_pairs = {
        (str(item.get("assetId", "")).strip(),
         str(item.get("filename", "")).replace("\\", "/").strip())
        for item in requested_retry_targets if isinstance(item, dict)
    }
    cached_retry_pairs = {
        (str(item.get("assetId", "")).strip(),
         str(item.get("filename", "")).replace("\\", "/").strip())
        for item in ((cached_retry_plan or {}).get("assets", [])) if isinstance(item, dict)
    }
    if (production_retry_feedback and same_qa_repair_generation and requested_retry_pairs
            and requested_retry_pairs.issubset(cached_retry_pairs)
            and all((art_output / "assets" / filename).is_file()
                    for _, filename in requested_retry_pairs)):
        # A prior interrupted agent may have widened repair-targets.json. The
        # user's QA request is authoritative: keep the already generated exact
        # targets and discard undeclared extras instead of rerunning all artwork.
        cached_retry_plan["assets"] = [
            item for item in cached_retry_plan.get("assets", [])
            if isinstance(item, dict) and (
                str(item.get("assetId", "")).strip(),
                str(item.get("filename", "")).replace("\\", "/").strip(),
            ) in requested_retry_pairs
        ]
        write_json(art_output / "repair-targets.json", cached_retry_plan)
        cached_retry_pairs = requested_retry_pairs
    reuse_retry_art_output = bool(
        production_retry_feedback
        and same_qa_repair_generation
        and requested_retry_pairs
        and requested_retry_pairs == cached_retry_pairs
        and (art_output / "result.json").is_file()
        and (art_output / "art-report.md").is_file()
        and (art_output / "art-requirements.json").is_file()
        and all((art_output / "assets" / filename).is_file()
                for _, filename in requested_retry_pairs)
    )
    art_checkpoint = run / "art-delivery-checkpoint.json"
    generation_signature = (
        art_delivery_input_signature(input_dir) if not reuse_existing_art and not production_retry_feedback else ""
    )
    checkpoint = read_json(art_checkpoint) if generation_signature else None
    reuse_art_candidate = bool(
        isinstance(checkpoint, dict) and checkpoint.get("inputs") == generation_signature
        and (art_output / "art-report.md").is_file()
        and (art_output / "art-requirements.json").is_file()
    )

    art_task_id = f"{row['id']}:art:{version}"
    create_assignment(
        run / "art-assignment.json", art_task_id, "美术 Agent",
        ["PRD", f"已批准 UI {version}", "五张批准 UI 页面", "UI 初步素材合同", "素材 Agent 九宫格分析", "已提取 UI 素材"],
        ["nine-slice-analysis.json", "art-requirements.json", "art-report.md", "required-assets.json", "assets/（需要补充时）"],
        ["逐页完成九宫格二次判定", "判断是否缺少美术", "合同中的必需 PNG 逐项齐全", "风格、尺寸和透明边缘可交付", "未验证范围明确"],
    )
    set_job_status(row["id"], "art_design", f"美术 Agent 正在依据 {version} UI 补齐并统一游戏素材。")
    if reuse_existing_art:
        set_job_status(
            row["id"], "art_design",
            f"{version} 现有美术素材已通过合同复检，正在跳过重复生成并进入动画。",
        )
    elif reuse_art_candidate:
        set_job_status(row["id"], "art_design", f"{version} 正在复检上次生成的美术候选，不重复生成。")
    elif reuse_retry_art_output:
        set_job_status(
            row["id"], "art_design",
            f"{version} 已复用同一批 {len(requested_retry_pairs)} 项返修候选，正在重新执行合同和像素门禁。",
        )
    art_prompt = (
        "Read ../input/asset-validation-errors.json before changing any artwork. It contains the exact failures "
        "from the previous local pixel validation. Repair only the listed files and preserve every other formal asset. "
        "Do not infer a replacement canvas size from prose notes; the manifest dimensions field and the validation "
        "error are authoritative. An empty error list is not permission to redraw existing artwork. "
        "IMPORTANT ASSET ACCEPTANCE RULES: honor the explicit dimensions field when present. Sizes embedded in notes "
        "may describe a source page, display slot, or extracted object; preserve an existing file when its actual size "
        "matches one of those documented roles and the validation error list does not reject it. "
        "A small screenshot icon that is low-resolution, off-center, cropped, contaminated by a card/background, or occluded is reference-only. "
        "Use $repair-game-art-assets and $imagegen to inpaint or redraw it at the contracted resolution; never ship the raw crop. "
        "你是小游戏美术 Agent。读取 ../input/PRD.md、../input/asset-plan.md、../input/required-assets.json、../input/handoff.md、"
        "../input/nine-slice-analysis.json、批准的五张 UI 页面和已提取 UI 素材。先判断是否还有缺失、遮挡、风格不一致或不能直接交给 Cocos 的美术资源。"
        "required-assets.json 是本轮锁定的逐项交付合同：delivery=file 且 required=true 的每个 filename 都必须在 assets/ 中实际存在；"
        "如果 ../input/current-art 存在，它是已经完成或返修通过的正式素材：必须优先复用，不得无理由重绘、改色或覆盖；"
        "只补齐合同中仍然缺失或明确有缺陷的项目。"
        "如果 ../input/retry-request.json 存在，这是用户本轮明确提出的生产返工要求，必须逐字读取；"
        "同时读取 ../input/retry-evidence/ 中可用的上一轮 QA 报告和视觉对照。不得因旧素材通过尺寸或透明通道检查就忽略用户指出的视觉缺陷。"
        "返工时还必须输出 repair-targets.json，格式为 {\"schema\":1,\"artRequired\":true|false,"
        "\"reason\":\"对本轮意见的判断\",\"assets\":[{\"assetId\":\"ui_x\",\"filename\":\"ui_x.png\","
        "\"reason\":\"该文件与本轮意见的直接对应关系\"}]}。只列出本轮意见直接要求返修的正式素材；"
        "其他素材不得输出到 assets/，不得借返工整体重绘。artRequired=true 时必须交付清单中每个目标的新 PNG。"
        "合同标记 renderMode=nine-slice 的素材必须制作成无文字、可平铺中央区域的紧凑底板；圆角、描边、高光和阴影必须完全落在 nineSlice 保护区内。"
        "如果某项未声明 dimensions，可在当前目录的 required-assets.json 中交付该素材的 id、filename 与 dimensions=[实际 PNG 宽,实际 PNG 高]。"
        "notes 只有一个明确像素尺寸时，交付 PNG 尺寸必须与其一致。"
        "原合同已声明的 dimensions 和九宫格保护区保持不变。"
        "批准 UI 中的品牌 Logo、手绘标题、立体描边字、弧形字和结果页装饰字必须按合同制作完整透明 PNG；"
        "不得拆成系统字体加近似描边，不得把它们误判为普通 Label、程序动画或无需美术。"
        "未出现在 UI 截图里的 PRD 必需变体也必须按同一画风、画布、尺度和命名补齐，不能缩减合同或用一张代理图冒充多种。"
        "必须写 art-requirements.json，格式为 {\"required\": true|false, \"reason\": \"...\"}，并写 art-report.md。"
        "如需制作，使用 $imagegen、$repair-game-art-assets 和 $validate-game-ui-assembly；必要时使用"
        "$extract-game-ui-assets。把可交付透明 PNG 放入 assets/，不要把整页截图冒充独立素材。"
        "如无需新增素材，也必须明确说明现有 UI 素材为何足够。所有输出写入当前目录。"
        + (("\n\n本轮生产返工意见（优先于历史意见）：\n" + production_retry_feedback)
           if production_retry_feedback else "")
    )
    art_prompt, art_timeout, agent_config = studio_agent_execution("art-designer", art_prompt, run)
    (run / "art-prompt.md").write_text(art_prompt, encoding="utf-8")
    if reuse_existing_art:
        shutil.copy2(art_target / "art-report.md", art_output / "art-report.md")
        shutil.copy2(art_target / "art-requirements.json", art_output / "art-requirements.json")
        write_json(art_output / "result.json", {
            "summary": "Existing production artwork passed the current contract; generation skipped."
        })
    elif not reuse_retry_art_output and not reuse_art_candidate:
        art_checkpoint.unlink(missing_ok=True)
        run_command(
            studio_agent_args([codex, "-a", "never", "exec", "--sandbox", "workspace-write", "--json",
             "--output-schema", str(schema), "-o", str(art_output / "result.json"), "-"], agent_config),
            art_output, run / "art.log", art_timeout, prompt=art_prompt.encode("utf-8"),
        )
        if production_retry_feedback and requested_qa_fingerprint:
            write_json(art_output / "repair-cache.json", {
                "schema": 1,
                "qaFingerprint": requested_qa_fingerprint,
                "generatedAt": now_iso(),
                "targets": [
                    {"assetId": asset_id, "filename": filename}
                    for asset_id, filename in sorted(requested_retry_pairs)
                ],
            })
    art_requirements = read_json(art_output / "art-requirements.json")
    if (not isinstance(art_requirements, dict) or not isinstance(art_requirements.get("required"), bool)
            or not (art_output / "art-report.md").is_file()):
        art_checkpoint.unlink(missing_ok=True)
        raise RuntimeError("美术 Agent 缺少 art-requirements.json 或 art-report.md。")
    if generation_signature:
        write_json(art_checkpoint, {"schema": 1, "inputs": generation_signature})
    retry_target_files = set()
    retry_plan = None
    if production_retry_feedback:
        retry_plan = read_json(art_output / "repair-targets.json")
        requested_targets = retry_request.get("repairTargets", [])
        contract_additions, contract_addition_errors = extend_asset_contract_for_qa_repair(
            required_manifest, requested_targets, art_output / "assets",
        )
        if contract_addition_errors:
            raise RuntimeError(
                "UI 素材 QA 新增分层无法写入正式合同：" + "；".join(contract_addition_errors)
            )
        if contract_additions:
            contract_record = {
                "schema": 1,
                "extendedAt": now_iso(),
                "source": "ui_asset_qa_repair",
                "assets": contract_additions,
            }
            write_json(run / "ui-asset-qa-contract-extension.json", contract_record)
            write_json(required_assets_path, required_manifest)
        retry_target_errors = production_retry_target_errors(required_manifest, retry_plan)
        if isinstance(requested_targets, list) and requested_targets:
            expected_targets = {
                (str(item.get("assetId", "")).strip(),
                 str(item.get("filename", "")).replace("\\", "/").strip())
                for item in requested_targets if isinstance(item, dict)
            }
            delivered_targets = {
                (str(item.get("assetId", "")).strip(),
                 str(item.get("filename", "")).replace("\\", "/").strip())
                for item in ((retry_plan or {}).get("assets", [])) if isinstance(item, dict)
            }
            if delivered_targets != expected_targets:
                missing = sorted(asset_id or filename for asset_id, filename in expected_targets - delivered_targets)
                extra = sorted(asset_id or filename for asset_id, filename in delivered_targets - expected_targets)
                if missing:
                    retry_target_errors.append("遗漏 QA 指定返修目标：" + "、".join(missing))
                if extra:
                    retry_target_errors.append("擅自扩大 QA 返修范围：" + "、".join(extra))
        if retry_target_errors:
            raise RuntimeError("美术 Agent 未按本轮返工意见声明替换范围：" + "；".join(retry_target_errors))
        retry_target_files = {
            str(item.get("filename", "")).replace("\\", "/")
            for item in retry_plan.get("assets", []) if isinstance(item, dict)
        }
        missing_retry_outputs = [
            filename for filename in sorted(retry_target_files)
            if not (art_output / "assets" / filename).is_file()
        ]
        if retry_plan.get("artRequired") and missing_retry_outputs:
            raise RuntimeError("美术返工声明了目标但未交付新文件：" + "、".join(missing_retry_outputs))
    preserve_existing_art = reuse_existing_art or (
        (input_dir / "current-art").is_dir()
        and ((run / "art-main-review.json").is_file() or bool(production_retry_feedback))
    )
    baseline = input_dir / "current-art" if preserve_existing_art and not reuse_existing_art else None
    replaceable = None
    if preserve_existing_art:
        effective_art = baseline or art_target
        replaceable = set(missing_required_assets(required_manifest, effective_art))
        replaceable.update(failed_required_asset_files(
            required_manifest, existing_file_errors, existing_visual_errors,
        ))
        replaceable.update(retry_target_files)
    try:
        required_manifest = publish_art_delivery(
            art_target, art_output, required_manifest, render_analysis_path,
            preliminary_manifest=preliminary_manifest, baseline=baseline, replaceable_files=replaceable,
            retry_targets=retry_target_files if retry_plan is not None else None,
            backup_dir=retry_archive / "replaced-assets" if production_retry_feedback and retry_archive else None,
        )
    except ArtDeliveryValidationError:
        art_checkpoint.unlink(missing_ok=True)
        raise

    overview = generate_asset_overview(row, version)
    nine_slice_evidence = generate_nine_slice_preview(row, version)

    qa_art_input = input_dir / "qa-art"
    if qa_art_input.is_dir():
        shutil.rmtree(qa_art_input)
    shutil.copytree(art_target, qa_art_input)
    reusable_asset_qa_report = reusable_ui_asset_qa_report(
        asset_qa_output, required_manifest, [qa_art_input, input_dir / "screens"]
    )
    if reusable_asset_qa_report is None:
        # The QA agent writes executable checks into this folder. Reusing a
        # stale run can preserve hard-coded conclusions and make a repaired
        # asset fail forever, so a changed input always starts a fresh review.
        reset_ui_asset_qa_output(asset_qa_output, workspace)
    asset_qa_task_id = f"{row['id']}:ui-asset-qa:{version}"
    create_assignment(
        run / "ui-asset-qa-assignment.json", asset_qa_task_id, "UI 素材 QA Agent",
        ["五张批准 UI 页面", "正式独立 PNG", "required-assets.json", "nine-slice-analysis.json"],
        ["ui-asset-qa.json", "assembly/start.png", "assembly/level-select.png",
         "assembly/gameplay.png", "assembly/result-win.png", "assembly/result-lose.png"],
        ["逐项覆盖正式素材合同", "用独立素材实际重拼五张页面", "检查参考图一致性、比例、层级和透明边缘",
         "检查装饰字和品牌标题未被系统字体替代", "检查九宫格拉伸不破坏圆角、描边、阴影或装饰",
         "阻塞缺陷给出关联素材、证据和返修目标"],
    )
    asset_qa_prompt = (
        "This is a fresh review of the current formal assets. Generate all evidence and checks again from "
        "../input/qa-art and ../input/screens. Do not reuse a previous qa_render.py, qa_report.py, report, "
        "assembly image, defect conclusion, or cached measurement. Every defect must be conditional on "
        "measurements or visible evidence from the current files; never hard-code an expected defect or "
        "unconditionally emit one. A repaired asset that now satisfies the approved UI must be allowed to pass. "
        "Use this stable nine-slice seam policy instead of inventing a new threshold per run: a seam may be "
        "blocking/major only when its maximum premultiplied RGBA jump is at least 45/255, at least three "
        "rows or columns at that seam are at least 20/255, and the assembled page visibly shows the same kink. "
        "A single-pixel maximum, an approved-source gradient, or a numerical seam without visible page evidence "
        "must not block the gate. Record lesser appearance differences as minor at most. "
        "Use a dedicated exact-size compact-label sprite when the formal contract provides one. "
        "Do not compress a larger nine-slice title plate below its documented minimum height, and do not report "
        "that misuse as an artwork defect when the dedicated sprite is present. "
        "Honor stretchAxes=horizontal: assemble the target width at the PNG source height, then uniformly scale "
        "the complete result to the requested display height. Do not vertically nine-slice protected rounded caps. "
        "你是独立 UI 素材 QA Agent。必须使用 $validate-game-ui-assembly，读取 ../input/screens/ 下五张已批准 UI、"
        "../input/qa-art/required-assets.json、nine-slice-analysis.json 和全部正式独立素材。"
        "这是开发前门禁，不是开发后的实机 QA。必须只用正式独立素材实际重拼首页、选关页、游戏页、胜利页和失败页；"
        "禁止把批准 UI 整张截图或大块截图当背景来掩盖缺失素材。对照批准 UI 检查每个素材的身份、造型、画风、"
        "比例、留白、锚点、层级、遮挡补绘、透明边缘和状态；重点检查品牌 Logo、手绘标题、立体描边字、弧形字和"
        "结果页装饰字是否为正确透明 PNG，而非系统字体近似；对每个 nine-slice 素材按合同四边保护区制作横向和纵向"
        "拉伸检查，圆角、描边、高光、阴影和装饰不得变形或被切断。"
        "把五张实际拼装证据写入 assembly/start.png、level-select.png、gameplay.png、result-win.png、result-lose.png。"
        "同时写 ui-asset-qa.json，严格格式为："
        "{\"schema\":1,\"passed\":true|false,"
        "\"reviewedPages\":[\"start.png\",\"level-select.png\",\"gameplay.png\",\"result-win.png\",\"result-lose.png\"],"
        "\"checkedAssetIds\":[\"合同中每个 required file 素材 id\"],"
        "\"checks\":[{\"id\":\"QA-01\",\"criterion\":\"...\",\"passed\":true,\"evidence\":\"assembly/start.png\"}],"
        "\"defects\":[{\"id\":\"QA-01\",\"severity\":\"blocking|major|minor\",\"page\":\"start.png\","
        "\"expected\":\"...\",\"actual\":\"...\",\"evidence\":\"assembly/start.png\",\"assetIds\":[\"ui_x\"]}],"
        "\"repairTargets\":[{\"assetId\":\"ui_x\",\"filename\":\"ui_x.png\",\"reason\":\"...\"}],\"summary\":\"...\"}。"
        "任何 blocking 或 major 缺陷都必须 passed=false；只有 minor 缺陷时必须 passed=true。"
        "repairTargets 只能列出 blocking/major 直接关联的最小素材集合，minor 素材不得进入返修目标。"
        "不要因同一视觉问题改写缺陷编号或拆分缺陷来扩大返修范围。所有输出写入当前目录。"
    )
    asset_qa_prompt, qa_timeout, qa_agent_config = studio_agent_execution("ui-asset-qa", asset_qa_prompt, run)
    (run / "ui-asset-qa-prompt.md").write_text(asset_qa_prompt, encoding="utf-8")
    if reusable_asset_qa_report is None:
        set_job_status(row["id"], "asset_qa", "美术素材已交付，UI 素材 QA 正在用独立素材重拼五张批准页面。")
        run_command(
            studio_agent_args([codex, "-a", "never", "exec", "--sandbox", "workspace-write", "--json",
             "--output-schema", str(schema), "-o", str(asset_qa_output / "result.json"), "-"], qa_agent_config),
            asset_qa_output, run / "ui-asset-qa.log", qa_timeout, prompt=asset_qa_prompt.encode("utf-8"),
        )
        asset_qa_report = read_json(asset_qa_output / "ui-asset-qa.json")
    else:
        asset_qa_report = reusable_asset_qa_report
        set_job_status(
            row["id"], "asset_qa",
            "当前正式素材与已通过的 UI 素材 QA 输入一致，正在复用验收证据并继续流程。",
        )
        (run / "ui-asset-qa.log").write_text(
            "Reused the current passing UI asset QA report because no formal PNG, contract, or approved screen changed.\n",
            encoding="utf-8",
        )
    asset_qa_validation_errors = ui_asset_qa_errors(asset_qa_report, asset_qa_output, required_manifest)
    asset_qa_target = root / "03_assets" / version / "qa"
    asset_qa_target.mkdir(parents=True, exist_ok=True)
    if (asset_qa_output / "ui-asset-qa.json").is_file():
        shutil.copy2(asset_qa_output / "ui-asset-qa.json", asset_qa_target / "ui-asset-qa.json")
    if (asset_qa_output / "assembly").is_dir():
        shutil.copytree(asset_qa_output / "assembly", asset_qa_target / "assembly", dirs_exist_ok=True)
    if asset_qa_validation_errors:
        raise RuntimeError("UI 素材 QA 交付无效：" + "；".join(asset_qa_validation_errors))
    if not asset_qa_report.get("passed"):
        defect_summary = "；".join(
            f"{item.get('id', 'QA')} {item.get('actual', '')}"
            for item in asset_qa_report.get("defects", [])[:6] if isinstance(item, dict)
        ) or str(asset_qa_report.get("summary", "素材与批准 UI 不一致"))
        raise RuntimeError("UI 素材 QA 未通过：" + defect_summary)

    auto_repair_marker = run / "ui-asset-qa-auto-repair.json"
    auto_repair_state = read_json(auto_repair_marker)
    if isinstance(auto_repair_state, dict):
        auto_repair_state["passedAt"] = now_iso()
        auto_repair_state["passed"] = True
        write_json(auto_repair_marker, auto_repair_state)

    set_job_status(row["id"], "main_review_art", "美术 Agent 已交付，主 Agent 正在验收美术素材和素材总览图。")
    main_agent_review(run / "art-main-review.json", art_task_id, "美术 Agent", [
        ("五张 UI 页面均已完成九宫格二次分析", not render_contract_errors, "nine-slice-analysis.json"),
        ("素材 Agent 修订后的渲染合同已锁定", (art_target / "required-assets.json").is_file(), "required-assets.json"),
        ("美术需求判断有效", isinstance(art_requirements.get("required"), bool), "art-requirements.json"),
        ("美术交付说明存在", (art_target / "art-report.md").is_file(), "art-report.md"),
        ("需要补充时已交付素材", not art_requirements["required"] or any(path.suffix.lower() == ".png" for path in art_target.rglob("*")), "03_assets/production"),
        ("素材合同中的必需 PNG 逐项齐全", not missing_required_assets(required_manifest, art_target), "required-assets.json"),
        ("资源网站素材总览图已生成", overview.get("assetCount", 0) > 0, "03_assets/showcase/asset-overview.png"),
        ("九宫格双尺寸拉伸预览已生成", (not any(
            item.get("renderMode") == "nine-slice" for item in required_manifest.get("assets", [])
        ) or (nine_slice_evidence.get("assetCount", 0) > 0
              and (root / "03_assets" / version / "showcase" / "nine-slice-preview.png").is_file())),
         "03_assets/showcase/nine-slice-preview.png"),
        ("独立 UI 素材 QA 已重拼五张页面并通过", asset_qa_report.get("passed") is True,
         "03_assets/qa/ui-asset-qa.json"),
    ], "美术素材、交付说明和资源网站总览图齐全，可以派发动画任务。")

    if isinstance(asset_qa_only_request, dict):
        existing_summary = read_json(run / "production-summary.json")
        motion_target = root / "04_motion" / version
        audio_target = root / "05_audio" / version
        if (isinstance(existing_summary, dict)
                and (motion_target / "motion-report.md").is_file()
                and (audio_target / "audio-report.md").is_file()):
            existing_summary["uiAssetQa"] = asset_qa_report
            existing_summary["uiAssetQaBackfilledAt"] = now_iso()
            write_json(run / "production-summary.json", existing_summary)
            asset_qa_only_request_path.unlink(missing_ok=True)
            (run / "failure.json").unlink(missing_ok=True)
            set_job_status(
                row["id"], "production_review",
                f"{version} 现有素材已完成 UI 素材 QA；动画和音效沿用原交付，等待你重新确认素材包。",
            )
            return

    motion_task_id = f"{row['id']}:motion:{version}"
    create_assignment(
        run / "motion-assignment.json", motion_task_id, "动画 Agent",
        ["PRD", f"已批准 UI {version}", "美术交付", "角色与特效素材", "造趣动效知识库",
         f"分类动效资料库：{motion_library_reference['category']}" if motion_library_reference else "未配置分类动效资料库"],
        ["motion-requirements.json", "motion-reference-selection.json", "motion-report.md", "motion-spec.json", "frames/（序列帧方案时）"],
        ["判断 frames/tween/none", "按同类游戏比较反馈链路", "高频操作轻快且不阻塞", "关键爽点具有预备/命中/收束",
         "合法与拒绝反馈可区分", "记录帧率、循环与锚点", "序列帧可连播", "Cocos 触发规格明确"],
    )
    set_job_status(row["id"], "motion_design", "美术交付完成，动画 Agent 正在判断并制作必要动画。")
    motion_prompt = (
        "你是小游戏动画 Agent。读取 ../input 中的 PRD、UI 交接资料和 ../art-output 的美术交付。"
        "同时完整读取 ../input/motion-knowledge/README.md、principles.md、sources.json 和 patterns.json。"
        "如果 ../input/user-motion-reference 存在，它是用户明确指定的项目动效参考；必须读取其中的分析文档并查看可用视频，"
        "只迁移运动路径、时序、反馈层级与音画同步，不得复制参考游戏的 UI、美术、角色、图标、标题或商业标识。"
        "先理解游戏类型、核心操作、触发频率、情绪、美术风格和手机性能预算，再从知识库选择合适模式；"
        + ("完整读取 ../input/motion-design-library/library.json 及 documents 中的分类动效档案。"
           "在 motion-reference-selection.json 中增加 libraryReference，格式为 "
           "{\"category\":\"...\",\"documentsReviewed\":[\"...\"],"
           "\"adopted\":[{\"event\":\"...\",\"pattern\":\"...\",\"adaptation\":\"...\"}],"
           "\"rejected\":[{\"pattern\":\"...\",\"reason\":\"...\"}]}。"
           "只迁移触发逻辑、时序、强度分层和音画同步，禁止复制第三方原动画、美术或品牌。" if motion_library_reference else "")
        + "禁止随机堆特效、禁止照搬第三方作品。必须写 motion-reference-selection.json，格式为 "
        "{\"selectedPatterns\":[{\"id\":\"...\",\"reason\":\"...\",\"adaptation\":\"...\"}],"
        "\"rejectedPatterns\":[{\"id\":\"...\",\"reason\":\"...\"}],\"gameMotionLanguage\":\"...\","
        "\"userReference\":{\"filesReviewed\":[\"...\"],\"adopted\":[\"...\"],\"rejected\":[\"...\"]}}。"
        "判断游戏是否需要角色动作、序列帧、特效帧或可由 Cocos Tween 实现的动效。"
        "必须写 motion-requirements.json，格式为 {\"required\": true|false, \"mode\": \"frames|tween|none\", \"reason\": \"...\"}，"
        "并写 motion-report.md 和 motion-spec.json；motion-spec.json 必须含 knowledgeRefs 数组，引用所选模式 ID，"
        "并为每个事件写目的、触发、强度、实现方式、时长、缓动、音效触发和 reducedMotion。若 mode=frames，使用 $imagegen 和 $validate-game-ui-assembly，"
        "把透明序列帧放入 frames/ 并记录帧率、循环、锚点和命名；若 mode=tween，只写可执行的节点、时长、缓动和循环规格；"
        "若不需要动画，mode=none 并解释原因。所有输出写入当前目录。"
        + (("\n\n本轮生产返工意见（只处理涉及动画的部分）：\n" + production_retry_feedback)
           if production_retry_feedback else "")
    )
    motion_prompt, motion_timeout, agent_config = studio_agent_execution("motion-designer", motion_prompt, run)
    (run / "motion-prompt.md").write_text(motion_prompt, encoding="utf-8")
    previous_failure = read_json(run / "failure.json") or {}
    motion_review = read_json(run / "motion-main-review.json") or {}
    resume_audio = (
        reuse_existing_art and not production_retry_feedback
        and previous_failure.get("stage") in ("audio_design", "main_review_audio")
        and motion_review.get("result") == "通过"
        and all((motion_output / name).is_file() for name in (
            "motion-requirements.json", "motion-report.md", "motion-spec.json", "motion-reference-selection.json",
        ))
    )
    if not resume_audio:
        run_command(
            studio_agent_args([codex, "-a", "never", "exec", "--sandbox", "workspace-write", "--json",
             "--output-schema", str(schema), "-o", str(motion_output / "result.json"), "-"], agent_config),
            motion_output, run / "motion.log", motion_timeout, prompt=motion_prompt.encode("utf-8"),
        )
    motion_requirements = read_json(motion_output / "motion-requirements.json")
    motion_selection = read_json(motion_output / "motion-reference-selection.json")
    motion_spec = read_json(motion_output / "motion-spec.json")
    required_motion_files = (
        motion_output / "motion-report.md", motion_output / "motion-spec.json",
        motion_output / "motion-reference-selection.json",
    )
    if (not motion_requirements or not isinstance(motion_requirements.get("required"), bool)
            or motion_requirements.get("mode") not in ("frames", "tween", "none")
            or any(not path.is_file() for path in required_motion_files)):
        raise RuntimeError("动画 Agent 缺少需求判断、动画报告或动效规格。")
    selected_patterns = motion_selection.get("selectedPatterns", []) if isinstance(motion_selection, dict) else None
    knowledge_refs = motion_spec.get("knowledgeRefs", []) if isinstance(motion_spec, dict) else None
    if (not isinstance(selected_patterns, list) or not isinstance(knowledge_refs, list)
            or (motion_requirements.get("mode") != "none" and (not selected_patterns or not knowledge_refs))):
        raise RuntimeError("动画 Agent 没有依据动效知识库完成选型或规格引用。")
    has_user_motion_reference = (input_dir / "user-motion-reference").is_dir()
    user_reference = motion_selection.get("userReference") if isinstance(motion_selection, dict) else None
    library_reference = motion_selection.get("libraryReference") if isinstance(motion_selection, dict) else None
    if (motion_library_reference
            and (not isinstance(library_reference, dict)
                 or library_reference.get("category") != motion_library_reference["category"]
                 or not library_reference.get("documentsReviewed")
                 or not isinstance(library_reference.get("adopted"), list)
                 or not isinstance(library_reference.get("rejected"), list))):
        raise RuntimeError("动画 Agent 未完整记录分类动效资料的采用、改造与拒绝范围。")
    if (has_user_motion_reference
            and (not isinstance(user_reference, dict)
                 or not isinstance(user_reference.get("filesReviewed"), list)
                 or not user_reference.get("filesReviewed")
                 or not isinstance(user_reference.get("adopted"), list)
                 or not user_reference.get("adopted")
                 or not isinstance(user_reference.get("rejected"), list))):
        raise RuntimeError("动画 Agent 未查看或未记录用户指定动效参考的采用与拒绝范围。")
    if motion_requirements.get("mode") == "frames" and not has_files(motion_output / "frames"):
        raise RuntimeError("动画 Agent 选择序列帧方案，但没有输出帧文件。")
    motion_target = root / "04_motion" / version
    motion_target.mkdir(parents=True, exist_ok=True)
    for source in (*required_motion_files, motion_output / "motion-requirements.json"):
        shutil.copy2(source, motion_target / source.name)
    if (motion_output / "frames").is_dir():
        shutil.copytree(motion_output / "frames", motion_target / "frames", dirs_exist_ok=True)
    set_job_status(row["id"], "main_review_motion", "动画 Agent 已交付，主 Agent 正在验收动画文件和规格。")
    main_agent_review(run / "motion-main-review.json", motion_task_id, "动画 Agent", [
        ("动画需求判断有效", motion_requirements.get("mode") in ("frames", "tween", "none"), "motion-requirements.json"),
        ("动画交付说明存在", (motion_target / "motion-report.md").is_file(), "motion-report.md"),
        ("Cocos 动画规格存在", (motion_target / "motion-spec.json").is_file(), "motion-spec.json"),
        ("动效知识库选型有记录", (motion_target / "motion-reference-selection.json").is_file(), "motion-reference-selection.json"),
        ("动画规格引用知识模式", motion_requirements.get("mode") == "none" or bool(knowledge_refs), "motion-spec.json#knowledgeRefs"),
        ("同类动效资料的采用与拒绝有记录", not motion_library_reference or bool(library_reference), "motion-reference-selection.json#libraryReference"),
        ("用户指定动效参考已实际审阅", not has_user_motion_reference or bool(user_reference), "motion-reference-selection.json#userReference"),
        ("序列帧方案已交付帧文件", motion_requirements.get("mode") != "frames" or has_files(motion_target / "frames"), "04_motion/frames"),
    ], "动画需求、帧文件和 Cocos 触发规格齐全，可以提交用户确认。")

    audio_task_id = f"{row['id']}:audio:{version}"
    create_assignment(
        run / "audio-assignment.json", audio_task_id, "音效设计 Agent",
        ["PRD", f"已批准 UI {version}", "美术交付", "动画与触发规格", "参考音效库索引", "8 个 CC0 默认音效母版及来源授权"],
        ["audio-requirements.json", "audio-library-selection.json", "audio-report.md", "audio-events.json", "clips/（每个事件可试听）"],
        ["先检索并比较候选音效", "点击/成功/失败/结算事件齐全", "避免连续触发叠音", "音量与循环规则明确", "每个事件具有可试听音频与来源标记"],
    )
    set_job_status(row["id"], "audio_design", "动画交付完成，音效设计 Agent 正在规划治愈、清晰的操作反馈。")
    audio_prompt = (
        "DEFAULT AUDIO KIT CONTRACT: Read ../input/audio-kit/README.md and sources.json, then use the eight MP3 files "
        "as immutable source masters. Do not synthesize replacements or overwrite the masters. Map every game audio event "
        "to one baseTrack and tune a project-specific copy. For a built-in track omit sourceMaster and libraryRelativePath. "
        "For an external library track use a copied sourceMaster plus libraryRelativePath and license; omit baseTrack. "
        "Every event must contain adaptationReason and transform with all "
        "numeric fields: pitchSemitones, playbackRate, gainDb, trimStartMs, maxDurationMs, fadeOutMs. Use maxDurationMs=0 when "
        "the full track is retained. Choose pitch, speed, envelope/trim and loudness for this game's mood, action frequency, "
        "visual weight and mobile speaker clarity. The workstation will render these settings into clips/. Include CC0 source "
        "attribution in audio-report.md. For combo variants, document semitone progression and reset behavior. Preserve the "
        "bgm_main loop contract from sources.json. "
        "你是休闲小游戏音效设计 Agent。读取 ../input/PRD.md、../art-output 和 ../motion-output 的交付。"
        + (
            "还必须先读取 ../input/audio-reference-library/README.md、音效逐条说明.md、来源索引.md 和 library.json。"
            "library.json 的 root 是只读音效库绝对路径。按当前游戏的事件、情绪、触发频率和手机扬声器表现检索并比较候选；"
            "只把最终选中的少量原始音频复制到当前目录 library-sources/，不得修改外部音效库，也不得整库复制。"
            "必须写 audio-library-selection.json，包含 candidatesReviewed、selected、rejected 和 fallbackReason；"
            "每个 selected 项记录事件、库内相对路径、来源项目、授权判断、选择理由和复制后的 sourceMaster。"
            "来源或授权无法确认的候选必须拒绝并说明，改用内置 CC0 母版。"
            if reference_audio_library else
            "当前未配置外部参考音效库，使用内置 CC0 母版并在报告中说明。"
        )
        + "必须写 audio-requirements.json、audio-report.md 与 audio-events.json。"
        "audio-events.json 格式为 {\"schema\":1,\"events\":[{\"id\":\"ui_click\",\"trigger\":\"...\","
        "\"baseTrack\":\"btn_click.mp3\",\"sourceMaster\":\"library-sources/S021.mp3\","
        "\"libraryRelativePath\":\"音频/...mp3\",\"license\":\"来源索引中的授权说明\",\"adaptationReason\":\"...\","
        "\"transform\":{\"pitchSemitones\":1,\"playbackRate\":1.02,\"gainDb\":-3,\"trimStartMs\":0,"
        "\"maxDurationMs\":100,\"fadeOutMs\":20},\"volume\":0.8,\"cooldownMs\":80,\"loop\":false}],"
        "\"mixing\":{}}。至少覆盖点击、有效操作、无效操作、消除/成功、失败和结算；"
        "同一操作不得因连点重复叠音。禁止填写 source=missing；默认母版的来源与授权必须写清。"
        + (("\n\n本轮生产返工意见（只处理涉及音效的部分）：\n" + production_retry_feedback)
           if production_retry_feedback else "")
    )
    audio_prompt, audio_timeout, agent_config = studio_agent_execution("audio-designer", audio_prompt, run)
    (run / "audio-prompt.md").write_text(audio_prompt, encoding="utf-8")
    audio_kit = input_dir / "audio-kit"
    previous_audio = read_json(audio_output / "audio-events.json")
    normalized_audio = normalize_default_audio_references(previous_audio, audio_kit, audio_output)
    previous_selection = read_json(audio_output / "audio-library-selection.json")
    reuse_audio = (
        resume_audio and isinstance(normalized_audio, dict) and normalized_audio.get("events")
        and read_development_result(audio_output / "result.json") is not None
        and isinstance(read_json(audio_output / "audio-requirements.json"), dict)
        and (audio_output / "audio-report.md").is_file()
        and (not reference_audio_library or has_audio_library_selection(previous_selection))
        and not default_audio_event_errors(normalized_audio, audio_kit, audio_output)
    )
    if reuse_audio:
        set_job_status(row["id"], "audio_design", f"{version} 已复用音效方案，正在渲染试听文件。")
    else:
        run_command(
            studio_agent_args([codex, "-a", "never", "exec", "--sandbox", "workspace-write", "--json",
             "--output-schema", str(schema), "-o", str(audio_output / "result.json"), "-"], agent_config),
            audio_output, run / "audio.log", audio_timeout, prompt=audio_prompt.encode("utf-8"),
        )
    audio_requirements = read_json(audio_output / "audio-requirements.json")
    audio_events = normalize_default_audio_references(read_json(audio_output / "audio-events.json"), audio_kit, audio_output)
    audio_selection = read_json(audio_output / "audio-library-selection.json")
    if (not isinstance(audio_requirements, dict) or not isinstance(audio_events, dict)
            or not audio_events.get("events") or not (audio_output / "audio-report.md").is_file()):
        raise RuntimeError("音效设计 Agent 缺少需求判断、事件映射或交付报告。")
    if reference_audio_library and not has_audio_library_selection(audio_selection):
        raise RuntimeError("音效设计 Agent 未记录参考音效库的候选比较与选用结果。")
    audio_contract_errors = default_audio_event_errors(audio_events, audio_kit, audio_output)
    if audio_contract_errors:
        raise RuntimeError("音效交付未按默认 8 音效母版完成适配：" + "；".join(audio_contract_errors))
    audio_events = ensure_audio_previews(audio_output, audio_events, audio_kit)
    missing_audio_clips = []
    for event in audio_events.get("events", []):
        source_value = str(event.get("source", "")) if isinstance(event, dict) else ""
        source = (audio_output / source_value).resolve() if source_value else None
        if (not source or not source.is_relative_to(audio_output.resolve()) or not source.is_file()
                or source.suffix.lower() not in AUDIO_SUFFIXES):
            missing_audio_clips.append(str(event.get("id", "unknown")))
    if missing_audio_clips:
        raise RuntimeError("音效事件缺少可试听文件：" + "、".join(missing_audio_clips))
    audio_target = root / "05_audio" / version
    audio_target.mkdir(parents=True, exist_ok=True)
    for source in (
            audio_output / "audio-requirements.json", audio_output / "audio-events.json",
            audio_output / "audio-report.md", audio_output / "audio-library-selection.json"):
        if source.is_file():
            shutil.copy2(source, audio_target / source.name)
    if (audio_output / "clips").is_dir():
        shutil.copytree(audio_output / "clips", audio_target / "clips", dirs_exist_ok=True)
    if (audio_output / "library-sources").is_dir():
        shutil.copytree(audio_output / "library-sources", audio_target / "source-masters", dirs_exist_ok=True)
    set_job_status(row["id"], "main_review_audio", "音效设计 Agent 已交付，主 Agent 正在检查事件覆盖、音量与防叠音规则。")
    main_agent_review(run / "audio-main-review.json", audio_task_id, "音效设计 Agent", [
        ("音效需求判断存在", bool(audio_requirements), "audio-requirements.json"),
        ("参考音效库候选与选择有记录", not reference_audio_library or bool(audio_selection), "audio-library-selection.json"),
        ("音效事件映射存在", bool(audio_events.get("events")), "audio-events.json"),
        ("音效交付报告存在", (audio_target / "audio-report.md").is_file(), "audio-report.md"),
        ("每个事件具有冷却规则", all("cooldownMs" in event for event in audio_events.get("events", [])), "audio-events.json"),
        ("每个事件均映射已选母版并记录调音参数", not audio_contract_errors, "audio-events.json#sourceMaster|baseTrack,transform"),
        ("调音后的音频副本已经实际渲染", all(
            event.get("renderedFromDefaultKit") or event.get("renderedFromReferenceLibrary")
            for event in audio_events.get("events", [])
        ), "05_audio/clips"),
        ("每个事件具有可试听音频", not missing_audio_clips, "05_audio/clips"),
    ], "音效事件、触发、混音与防叠音规则齐全，可以提交用户确认。")
    write_json(run / "production-summary.json", {
        "schema": 1, "version": version, "completed_at": now_iso(),
        "art": art_requirements, "motion": motion_requirements, "audio": audio_requirements,
        "uiAssetQa": asset_qa_report,
        "renderContract": {
            "reviewed": True,
            "uiAssetCount": len(ui_render_contract_targets(required_manifest)),
            "nineSliceCount": sum(
                1 for item in required_manifest.get("assets", [])
                if isinstance(item, dict) and item.get("renderMode") == "nine-slice"
            ),
            "analysis": "03_assets/%s/production/nine-slice-analysis.json" % version,
        },
        "overview": overview,
    })
    note = f"{version} 美术、动画和音效交付已完成，等待你确认后进入开发。"
    (run / "failure.json").unlink(missing_ok=True)
    set_job_status(row["id"], "production_review", note)


def repair_asset(row):
    root = Path(row["root"])
    version = approved_ui_version(row)
    request_file = asset_repair_queue_path(row, version) if version else None
    request = read_json(request_file) if request_file else None
    if not version or not isinstance(request, dict):
        raise RuntimeError("缺少单素材返修请求。")
    asset_id = request.get("assetId", "")
    repair_method = request.get("repairMethod", "auto")
    if repair_method not in ASSET_REPAIR_METHODS:
        raise RuntimeError("单素材返修方式无效。")
    repair_label, repair_instruction = ASSET_REPAIR_METHODS[repair_method]
    source = root / request.get("source", "")
    if (not re.fullmatch(r"[A-Za-z0-9_-]+", asset_id) or not source.is_file()
            or source.parent != root / "03_assets" / version / "production"
            or source.suffix.lower() not in UI_IMAGE_SUFFIXES):
        raise RuntimeError("单素材返修目标无效。")

    revision = next_asset_revision(row, version)
    archive = root / "03_assets" / version / "revisions" / revision
    run = production_run_path(row, version) / "repairs" / revision
    workspace = run / "workspace"
    archive.mkdir(parents=True, exist_ok=True)
    workspace.mkdir(parents=True, exist_ok=True)
    original = workspace / ("current" + source.suffix.lower())
    shutil.copy2(source, original)
    reference = None
    attachment = request.get("attachment", "")
    if attachment:
        candidate = (root / attachment).resolve()
        attachment_root = (root / "10_runs" / "conversations" / "assets").resolve()
        if candidate.is_relative_to(attachment_root) and candidate.is_file():
            reference = workspace / ("reference" + candidate.suffix.lower())
            shutil.copy2(candidate, reference)
    (workspace / "request.md").write_text(request.get("message", ""), encoding="utf-8")
    schema = workspace / ".studio-schema.json"
    schema.write_text(json.dumps(SCHEMA), encoding="utf-8")
    create_assignment(
        run / "assignment.json", f"{row['id']}:asset-repair:{version}:{revision}", "美术 Agent",
        [f"当前素材 {asset_id}", f"修复方式：{repair_label}", "用户返修意见", "可选参考图"],
        [source.name, "repair-report.md", "result.json"],
        ["只修改所选素材", "严格执行用户选择的修复方式", "保持稳定素材 ID", "透明边缘与遮挡补绘合格", "旧版本可追溯"],
    )
    codex = codex_executable()
    if not codex:
        raise RuntimeError("找不到 Codex CLI，请检查本机 PATH 和登录。")
    run_command(["git", "init", "-q"], workspace, run / "repair.log", 30)
    prompt = (
        f"你是小游戏单素材返修美术 Agent。本轮只允许修复 `{asset_id}`，不得重做其他素材。"
        f"读取 current{source.suffix.lower()} 和 request.md；如有 reference 图片，将其作为用户补充参考。"
        "必须使用 $repair-game-art-assets，并按技能要求在需要生成式修补时使用 $imagegen。"
        f"用户选择的修复方式是【{repair_label}】。强制执行规则：{repair_instruction}"
        "自动判断时必须先在报告中写明诊断和最终采用的具体方式；非自动模式不得擅自改成其他修复方式。"
        "重新裁切和透明边缘清理不得冒充高清重绘；局部补绘、高清复原和完全重新生成必须明确标记为生成式编辑，"
        "不得声称恢复了原图中不存在的像素。不要把整页截图当素材。"
        f"输出修复后的 `{source.name}`，文件名和素材 ID 必须保持不变；同时写 repair-report.md，"
        f"报告必须记录用户选择的【{repair_label}】、实际处理方法、输出尺寸变化、参考图使用情况和仍需人工确认的范围。"
        "不要修改 current 文件。"
    )
    prompt, art_timeout, agent_config = studio_agent_execution("art-designer", prompt, run)
    (run / "prompt.md").write_text(prompt, encoding="utf-8")
    args = [codex, "-a", "never", "exec", "--sandbox", "workspace-write", "--json",
            "--output-schema", str(schema), "-o", str(workspace / "result.json")]
    for image in (original, reference):
        if image:
            args.extend(["-i", str(image)])
    args.append("-")
    set_job_status(row["id"], "asset_repair", f"美术 Agent 正在返修素材 {asset_id}（{revision}）。")
    run_command(studio_agent_args(args, agent_config), workspace, run / "repair.log", art_timeout, prompt=prompt.encode("utf-8"))
    repaired = workspace / source.name
    report = workspace / "repair-report.md"
    if not repaired.is_file() or repaired.stat().st_size < 100 or not report.is_file():
        raise RuntimeError("美术 Agent 未交付有效的修复图片或返修报告。")

    shutil.copy2(source, archive / ("original" + source.suffix.lower()))
    shutil.copy2(repaired, archive / ("repaired" + source.suffix.lower()))
    shutil.copy2(report, archive / "repair-report.md")
    old_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    new_hash = hashlib.sha256(repaired.read_bytes()).hexdigest()
    if old_hash == new_hash:
        raise RuntimeError("返修图片与原图完全相同，请补充更明确的修改要求后重试。")
    validation = validate_asset_repair_candidate(original, repaired, repair_method)
    required_manifest = read_json(source.parent / "required-assets.json")
    if isinstance(required_manifest, dict):
        matching_assets = [
            item for item in required_manifest.get("assets", [])
            if isinstance(item, dict)
            and (item.get("id") == asset_id or item.get("filename") == source.name)
        ]
        if matching_assets:
            visual_contract_errors = cached_required_asset_visual_errors(
                {"schema": 1, "assets": matching_assets}, workspace,
            )
            validation["visualContractErrors"] = visual_contract_errors
            if visual_contract_errors:
                raise RuntimeError(
                    "Asset repair candidate failed the production visual contract: "
                    + "; ".join(visual_contract_errors)
                )
    write_json(workspace / "asset-repair-validation.json", validation)
    set_job_status(
        row["id"], "asset_repair",
        f"返修候选已生成，主 Agent 正在对照用户意见复核 {asset_id}（{revision}）。",
    )
    visual_review = review_asset_repair_visual(
        row, original, repaired, request, run, workspace,
    )
    shutil.copy2(workspace / "asset-repair-validation.json", archive / "asset-repair-validation.json")
    shutil.copy2(workspace / "asset-repair-review.json", archive / "asset-repair-review.json")
    shutil.copy2(repaired, source)
    try:
        generate_asset_overview(row, version)
    except Exception:
        shutil.copy2(original, source)
        raise
    revision_record = {
        "schema": 1, "revision": revision, "version": version, "assetId": asset_id,
        "message": request.get("message", ""), "attachment": attachment,
        "repairMethod": repair_method, "repairMethodLabel": repair_label,
        "originalSha256": old_hash, "repairedSha256": new_hash,
        "createdAt": now_iso(), "status": "pending_approval",
        "report": (archive / "repair-report.md").relative_to(root).as_posix(),
        "validation": (archive / "asset-repair-validation.json").relative_to(root).as_posix(),
        "visualReview": (archive / "asset-repair-review.json").relative_to(root).as_posix(),
        "validationSummary": validation,
        "visualReviewSummary": visual_review,
    }
    write_json(archive / "revision.json", revision_record)
    if request_file:
        request_file.unlink(missing_ok=True)
    approval = production_run_path(row, version) / "approval.json"
    if approval.is_file():
        shutil.copy2(approval, archive / "previous-approval.json")
        approval.unlink()
    production_complete = (production_run_path(row, version) / "production-summary.json").is_file()
    if production_complete:
        note = f"素材 {asset_id} 已按“{repair_label}”完成 {revision} 返修并更新总览图，等待你确认后重新开发。"
        next_status = "production_review"
    else:
        note = f"素材 {asset_id} 已完成 {revision} 返修并更新总览图；正在继续补齐动画和音效交付，完成前不能进入开发。"
        next_status = "production_queued"
    set_job_status(row["id"], next_status, note)
    append_conversation(row, "asset", version, asset_id, "agent", note, "revision_ready",
                        repair_method=repair_method)


def development_result_path(workspace, run):
    record = read_json(run / "codex-output.json") or {}
    name = record.get("file") if isinstance(record, dict) else None
    if isinstance(name, str) and re.fullmatch(
        rf"\.studio-result-{re.escape(run.name)}-[0-9a-f]{{32}}\.json", name,
    ):
        return workspace / name
    return workspace / f".studio-result-{run.name}.json"


def gameplay_regression_prompt(mode):
    return (
        f"\n\n必须交付 `{gameplay_qa.PLAN_FILES[mode]}`，工作台将实际操作 Cocos Web 成品。"
        "JSON 格式为 {\"schema\":1,\"win\":{\"seed\":17,\"level\":\"1\",\"steps\":[...]},"
        "\"loss\":{\"seed\":17,\"level\":\"1\",\"steps\":[...]}}。每条路线 2–40 步，关卡 ID 使用已批准关卡方案。"
        "steps 使用 input=click/tap（x,y）、drag/swipe（x,y,toX,toY）、key（key，如 ArrowLeft）、wait（必须带断言）。"
        "所有坐标相对第一个游戏 Canvas（0–1，左上为原点）；按 430×850 视口编写。"
        "每步可附 phase=menu/playing/win/loss 和 minMoves（已实际接受的核心操作次数）。"
        "两条路线都要用真实玩家输入从干净初始状态进入实际关卡，在 playing 断言至少一次核心操作生效，"
        "最后分别断言 win 或 loss 且 minMoves 至少为 1。每条路线 45 秒内可执行。"
        "仅当 URL 含 zaoqQa=1 时注册只读 window.__zaoqPlaytestState()，返回 {phase,moves,seed,level}。"
        "通过正常关卡选择和随机数初始化使用 URL 的 level（字符串）和 seed（整数）。"
        "phase、moves 必须来自真实游戏规则；初始 moves=0，只在核心玩法操作被规则接受后增加。"
        "Hook 不得推进规则、改写结算或返回预置结果。非 QA 启动按正常逻辑运行。"
        "保留现有可用的测试路线；从灰盒转正式时沿用原关卡、种子和操作意图，按正式布局调整坐标。"
        "仅在用户确认的玩法或关卡发生变化时更新预期，并在开发结果说明。"
    )


def require_gameplay_regression(row):
    run, _, _, qa = folders(row)
    if not (run / "gameplay-regression-required.json").is_file():
        return  # Existing review versions predate the regression gate.
    frozen = read_json(run / "gameplay-regression-plan.json") or {}
    report = read_json(qa / "gameplay-regression.json") or {}
    cases = report.get("cases") or {}
    version = approved_level_version(row)
    root = Path(row["root"])
    level = file_record(root, root / "01_product" / "levels" / str(version) / "level-plan.json", "level_plan")
    if (report.get("status") != "passed" or report.get("build") != run.name
            or not level or report.get("levelVersion") != version or report.get("levelSha256") != level["sha256"]
            or not frozen or report.get("planSha256") != gameplay_qa.plan_digest(frozen)
            or any(cases.get(outcome, {}).get("passed") is not True for outcome in gameplay_qa.OUTCOMES)
            or any(not (qa / name).is_file() for name in gameplay_qa.EVIDENCE)):
        raise ValueError("当前版本缺少有效的玩法回归证据，请重新构建并完成胜负复验。")


def approved_gameplay_baseline(row, attempt, level_hash):
    qa_root = Path(row["root"]) / "08_qa"
    for number in reversed(development_attempt_numbers(row)):
        if number >= row["attempt"]:
            continue
        prior = attempt.parent / f"build-{number:03d}"
        approval = read_json(prior / "graybox-approval.json") or {}
        report = read_json(qa_root / prior.name / "01" / "gameplay-regression.json") or {}
        if (approval.get("status") != "approved" or report.get("status") != "passed"
                or report.get("build") != prior.name or report.get("levelSha256") != level_hash):
            continue
        plan = read_json(prior / "gameplay-regression-plan.json") or {}
        if plan and report.get("planSha256") == gameplay_qa.plan_digest(plan):
            return {"build": prior.name, "plan": plan}
    return None


def produce(row):
    require_development_inputs(row)
    job = row["id"]
    graybox = development_build_mode(row) == "graybox"
    attempt, workspace, output, qa = folders(row)
    for directory in (attempt, workspace.parent, output, qa):
        directory.mkdir(parents=True, exist_ok=True)
    workspace_source = prepare_development_workspace(row, workspace)
    save_project(row)
    manifest = save_input_manifest(row)
    development_task_id = f"{row['id']}:development:build-{row['attempt']:03d}"
    if graybox:
        create_assignment(
            attempt / "assignment.json", development_task_id, "开发 Agent",
            ["已确认 PRD", "已批准关卡方案", "当前 Cocos 玩法代码", "本轮灰盒要求"],
            ["可打开的 Cocos 工程", "独立灰盒入口", "灰盒玩法脚本", "result.json"],
            ["只验证核心循环和关卡规则", "使用中性灰阶程序图形", "不接入 UI、美术、动画和音效", "不改写正式游戏资源", "工程可进入 Cocos 构建"],
        )
    else:
        create_assignment(
            attempt / "assignment.json", development_task_id, "开发 Agent",
            ["已确认 PRD", "开发 Agent 交接合同", "已批准完整 UI 页面", "页面层级与素材合同", "已批准美术、动画和音效", "上一版完整工程", "本轮返工意见"],
            ["可打开的 Cocos 工程", "assets/game/scripts", "assets/game/scenes", "assets/game/art/art-usage.json", "result.json"],
            ["核心循环实现", "操作和状态完整", "正式素材逐项接入", "玩法物品不使用代理图冒充", "按批准 UI 坐标、比例、层级和安全区拼装", "QA 视觉一致性达到 90%", "工程可进入 Cocos 构建"],
        )
    record_run(row, "queued", "开发输入已冻结，等待开发 Agent 执行。")
    update(job, "develop", "正在复用固定 Cocos 工程并调用 Codex；完成后提交 Git 版本。")
    for name in ("art", "motion", "audio", "scripts", "scenes"):
        (workspace / "assets" / "game" / name).mkdir(parents=True, exist_ok=True)
    folder = workspace / "production-input"
    if folder.is_dir() and folder.parent == workspace:
        shutil.rmtree(folder)
    folder.mkdir(exist_ok=True)
    production_manifest = {"schema": 1, "version": None, "assets": []}
    if graybox:
        write_json(folder / "production-assets.json", production_manifest)
    else:
        production_manifest = stage_development_assets(row, folder)
    level_version = current_prd_version(row)
    level_source = Path(row["root"]) / "01_product" / "levels" / str(level_version)
    for name in ("LEVEL-DESIGN.md", "level-plan.json", "level-change-plan.json"):
        if (level_source / name).is_file():
            shutil.copy2(level_source / name, folder / name)
    level_input = next((item for item in manifest["files"] if item["kind"] == "level_plan"), {})
    level_hash = level_input.get("sha256")
    regression_baseline = None
    if not graybox and level_hash:
        regression_baseline = approved_gameplay_baseline(row, attempt, level_hash)
        if regression_baseline:
            write_json(folder / "gameplay-baseline.json", regression_baseline)
    image_args = []
    if row["design"] and not graybox:
        design = Path(row["design"])
        image = folder / ("approved-ui" + design.suffix.lower())
        shutil.copy2(design, image)
        ui_version = approved_ui_version(row)
        ui_folder = Path(row["root"]) / "02_ui" / ui_version if ui_version else None
        if ui_folder and ui_folder.is_dir():
            for name in ("reference-brief.md", "ui-change-plan.json", "page-map.md", "asset-plan.md", "required-assets.json", "handoff.md", "main-review.json"):
                if (ui_folder / name).is_file():
                    if name == "required-assets.json":
                        stage_required_asset_contracts(
                            ui_folder / name, folder / name, production_manifest,
                        )
                    else:
                        shutil.copy2(ui_folder / name, folder / name)
            if (ui_folder / "screens").is_dir():
                shutil.copytree(ui_folder / "screens", folder / "approved-ui-screens", dirs_exist_ok=True)
            if not production_manifest["assets"] and (ui_folder / "assets").is_dir():
                shutil.copytree(ui_folder / "assets", folder / "ui-assets", dirs_exist_ok=True)
        image_args = ["-i", str(image)]
    if graybox:
        development_handoff = folder / "DEVELOPMENT-HANDOFF.md"
        development_handoff.write_text(
            "# 纯灰盒开发合同\n\n"
            "- 本构建只验证玩法、关卡规则、数值、状态流转和操作手感。\n"
            "- 禁止读取、复制、接入或调用正式 UI、美术、动画和音效。\n"
            "- 所有可见内容使用中性灰阶矩形、圆形、编号和系统文字表达。\n"
            "- 音频必须保持静音；不得引用 assets/game/audio 或正式资源。\n"
            "- 在当前工程中建立独立灰盒入口/场景，保留正式游戏文件，不覆盖正式页面与资源。\n"
            "- 新建的独立场景和玩法脚本放在 assets/graybox，入口场景命名为 Graybox.scene。"
            "也可按现有布局交付 assets/game/scenes/graybox-build-NNN.scene 和 assets/game/scripts/BuildNNNGraybox.ts。"
            "提交入口场景的 .meta，本轮构建将使用其中的 UUID。\n"
            "- QA 只检查启动、核心交互、规则与双视口稳定性，不做 UI 视觉一致性评分。\n",
            encoding="utf-8",
        )
    else:
        development_handoff = write_development_handoff(row, folder, production_manifest)
    schema = workspace / ".studio-schema.json"
    recovered_result = None
    current_failure = read_json(attempt / "failure.json") or {}
    recoverable_completed_result = (
        current_failure.get("type") in ("PermissionError", "TimeoutExpired")
        or current_failure.get("stage") in ("main_review_develop", "build", "test", "main_review_qa")
    )
    if recoverable_completed_result:
        recovered_result = read_development_result(development_result_path(workspace, attempt))
    if recovered_result is not None:
        write_json(attempt / "completion-recovery.json", {
            "schema": 1, "recoveredAt": now_iso(),
            "sourceBuild": f"build-{row['attempt']:03d}",
            "reason": "当前开发进程已写入有效最终结果；恢复该结果并继续验收，不重复调用开发 Agent。",
        })
    if recovered_result is None and row["attempt"] > 1:
        current_files = sorted(
            (item.get("path"), item.get("sha256")) for item in manifest.get("files", [])
            if isinstance(item, dict)
        )
        previous_failure = {}
        previous_files = []
        source_attempt = None
        for candidate in range(row["attempt"] - 1, 0, -1):
            previous_run = attempt.parent / f"build-{candidate:03d}"
            candidate_failure = read_json(previous_run / "failure.json") or {}
            if candidate_failure.get("type") != "TimeoutExpired":
                continue
            previous_manifest = read_json(previous_run / "input-manifest.json") or {}
            if manifest.get("feedback", "") != previous_manifest.get("feedback", ""):
                continue
            candidate_files = sorted(
                (item.get("path"), item.get("sha256"))
                for item in previous_manifest.get("files", []) if isinstance(item, dict)
            )
            if current_files == candidate_files:
                previous_failure = candidate_failure
                previous_files = candidate_files
                source_attempt = candidate
                break
        existing_result = None
        if source_attempt:
            previous_run = attempt.parent / f"build-{source_attempt:03d}"
            previous_result_path = development_result_path(workspace, previous_run)
            existing_result = read_development_result(previous_result_path)
            if existing_result is None and previous_result_path.name == f".studio-result-{previous_run.name}.json":
                existing_result = read_development_result(workspace / ".studio-result.json")
        if (previous_failure.get("type") == "TimeoutExpired" and current_files
                and current_files == previous_files and existing_result is not None):
            recovered_result = existing_result
            write_json(attempt / "completion-recovery.json", {
                "schema": 1, "recoveredAt": now_iso(),
                "sourceBuild": f"build-{source_attempt:03d}",
                "reason": "上一轮 Codex 已写入有效最终结果，但进程未正常退出并被超时误判。",
            })
    schema.write_text(json.dumps(SCHEMA), encoding="utf-8")
    formal_base = project_profile(row).get("formalProductionBase")
    formal_base_instruction = ""
    if formal_base and not graybox:
        formal_base_instruction = (
            f"已确认的玩法基线是灰盒 {formal_base}。基于当前固定 Cocos 工程的灰盒代码增量开发，"
            "保留已经验证的玩法、关卡规则、数值、状态和操作，接入已批准的正式 UI、美术、动画和音效。"
            "历史灰盒意见里的灰阶、静音限制只用于灰盒。\n\n"
        )
    standard_prompt = (
        "你是开发 Agent。在当前 Cocos Creator 2D 工程完成一个可验收的小游戏版本。"
        f"当前制作模式为 {project_production_mode(row)}；prototype 模式优先用程序图形和占位素材验证核心循环，standard 模式遵守全部正式视觉交付。"
        f"{formal_base_instruction}"
        "本轮固定输入记录在项目工作台的 input-manifest.json；用现有模板入口和素材，"
        "开始前必须完整读取 production-input/DEVELOPMENT-HANDOFF.md、approved-ui-screens/、page-map.md、"
        "asset-plan.md、required-assets.json 和 handoff.md。approved-ui-screens/start.png 与 gameplay.png "
        "分别是用户确认的首页和游戏页定稿，不是灵感图；启动后首页必须对应 start.png，点击开始/继续进入关卡后"
        "游戏页必须对应 gameplay.png。两页都必须按定稿的坐标、比例、间距、层级、底板和安全区拼装，"
        "430×850 截图各自的视觉一致性都必须达到 90%。关卡编号、完成数量、任务计数和继续/开始文案可随存档变化，"
        "但组件身份、样式、位置、尺寸、棋盘/卡槽结构和层级不得因此改变。"
        "参考图设计说明的读取规则见 DEVELOPMENT-HANDOFF.md，该说明缺席时以批准定稿和交接为准。"
        "production-input/production-assets.json 是已批准正式素材清单，art-assets 是唯一优先的美术输入；"
        "不得因为 ui-assets 中存在低清裁切图就覆盖同名正式素材。将正式素材复制到 assets/game/art/resources，保持稳定 assetId。"
        "凡清单 delivery=file 的正式图片，必须直接作为 Sprite 或明确适用的九宫格使用，禁止用 Graphics、纯色块、临时描边或近似程序图形替代。"
        "普通 Sprite 必须保持 sourceAspectRatio；需要适配容器时只可等比 contain/cover，不得 stretch。"
        "先读取 sourceSize、sourceAspectRatio 和透明留白，按可见主体决定视觉大小；素材本身有断线、缺边或错误时应标记阻塞并返回素材修复，不能在开发阶段偷偷重画。"
        "颜色变暗、锁定蒙层等运行状态可以叠加程序效果，但正式底图仍必须保留并记录。"
        "每个 item_* 玩法物品必须使用自己的同名图片，不得用杯子、毯子等少数代理图冒充其他物品。"
        "必须写 assets/game/art/art-usage.json，格式为 {\"schema\":1,\"assets\":[{\"assetId\":\"item_x\","
        "\"source\":\"production-input/art-assets/item_x.png\",\"destination\":\"assets/game/art/resources/item_x.png\","
        "\"status\":\"used|unused\",\"renderMode\":\"sprite|nine-slice\",\"nineSlice\":null,\"fitMode\":\"native|contain|cover\","
        "\"preserveAspect\":true,\"displaySize\":{\"width\":100,\"height\":100},"
        "\"usedBy\":[\"节点或脚本\"],\"reason\":\"未使用原因\"}]}。"
        "正式清单中的每个文件都必须记录；item_* 不允许 unused；其他未使用素材必须写明原因。"
        "production-input/LEVEL-DESIGN.md 和 level-plan.json 是关卡策划 Agent 的实现与 QA 依据。"
        "不得改写生产输入或历史构建。实现 PRD 的核心循环、操作反馈、页面状态与首版边界，"
        "将游戏代码和资源分别放入 assets/game/scripts、scenes、art、motion、audio。"
        "确保入口场景可构建，核心操作可重复，并避免连续触发造成重复音效或状态叠加。"
        "完成后自检场景入口、核心循环、暂停/结果状态和连续操作，最终按 schema 概述实际改动。\n\n"
        "固定输入：" + json.dumps(manifest, ensure_ascii=False, indent=2) + "\n\n"
        "已确认 PRD：\n"
        + row["brief"] + "\n\n本轮返工意见：\n" + row["feedback"]
    )
    graybox_prompt = (
        "你是开发 Agent。基于当前 Cocos Creator 工程制作独立的纯灰盒测试构建，不从头重做正式游戏。"
        "开始前只读取 production-input/DEVELOPMENT-HANDOFF.md、LEVEL-DESIGN.md、level-plan.json、"
        "level-change-plan.json、已确认 PRD 和本轮意见。"
        "严禁读取、复制、接入或引用任何批准 UI、art-assets、ui-assets、motion、audio、正式截图和正式音频；"
        "本轮 production-assets.json 为空是有意设计。"
        "保留现有正式工程文件，但新建独立灰盒场景/入口并让本轮 Web 构建从该入口启动。"
        "画面只允许中性灰、白、黑的程序矩形/圆形、编号、分类标签和系统文字；"
        "不得使用原游戏 Logo、角色、物品图、背景、装饰、粒子、动画或声音。"
        "运行时必须静音，不注册音频事件，不加载 assets/game/audio。"
        "优先复用当前工程已有的玩法和关卡逻辑，只对规则、数值、状态和操作做增量调整；"
        "正式游戏 UI 和素材不得覆盖。"
        "灰盒必须能选择关卡、开始、完成核心操作、显示任务/暂存槽/锁定状态/进度，并可暂停、重开和结束。"
        "完成后自检入口、核心循环、连续操作和胜负状态，按 schema 概述实际改动。\n\n"
        "固定输入：" + json.dumps(manifest, ensure_ascii=False, indent=2) + "\n\n"
        "已确认 PRD：\n" + row["brief"] + "\n\n本轮灰盒要求：\n" + row["feedback"]
    )
    prompt = (graybox_prompt if graybox else standard_prompt) + (
        "\n\n当前目录是该项目唯一的 Cocos 工程。所有开发在现有工程内增量完成，"
        "禁止复制工程、创建分版本 Cocos 工程或备份源码。只提交源码和必要的轻量自检结果，"
        "不要自行生成、归档或复制 Web 试玩包，也不要在工程内留下浏览器用户目录。"
        "开发验收后由工作台统一执行一次 Cocos Web 构建和浏览器 QA，并用 Git 记录版本。"
    )
    mode = "graybox" if graybox else "standard"
    regression_file = workspace / gameplay_qa.PLAN_FILES[mode]
    regression_marker = attempt / "gameplay-regression-required.json"
    if recovered_result is None or regression_file.is_file():
        write_json(regression_marker, {"schema": 1, "mode": mode})
    prompt += gameplay_regression_prompt(mode)
    if regression_baseline:
        prompt += "\n关卡配置沿用批准灰盒，请读取 production-input/gameplay-baseline.json。两条路线必须使用基线的关卡和种子。"
    prompt, developer_timeout, agent_config = studio_agent_execution("developer", prompt, attempt)
    (attempt / "prompt.md").write_text(prompt, encoding="utf-8")
    if recovered_result is None:
        codex = codex_executable()
        if not codex:
            raise RuntimeError("找不到 Codex CLI，请检查本机 PATH 和登录。")
        result_name = f".studio-result-{attempt.name}-{uuid.uuid4().hex}.json"
        write_json(attempt / "codex-output.json", {"file": result_name})
        result = run_command(
            studio_agent_args([codex, "-a", "never", "exec", "--sandbox", "workspace-write", "--json",
             "--output-schema", schema.name, "-o", result_name, *image_args, "-"], agent_config),
            workspace, attempt / "codex.log", developer_timeout, prompt=prompt.encode("utf-8"),
            completion_file=workspace / result_name,
        )
    else:
        result = recovered_result
        with (attempt / "codex.log").open("a", encoding="utf-8") as log:
            log.write("\nRecovered the valid Codex result from an earlier run.\n")
    if result is None:
        raise RuntimeError("Codex 没有返回有效的开发结果。")
    write_json(attempt / "result.json", {
        "schema": 1, "build": f"build-{row['attempt']:03d}",
        "completed_at": now_iso(), "agent": "开发 Agent",
        "workspace": workspace.relative_to(Path(row["root"])).as_posix(),
        "workspaceSource": workspace_source, **result,
    })
    record_run(row, "develop", "开发 Agent 已交付工程修改。", "passed", summary=result["summary"])
    update(job, "main_review_develop", "开发 Agent 已交付，主 Agent 正在检查工程和核心文件。")
    asset_usage = validate_development_asset_usage(production_manifest, workspace)
    write_json(attempt / "art-usage-validation.json", asset_usage)
    graybox_sources = graybox_source_paths(workspace, attempt.name) if graybox else None
    graybox_scene = graybox_sources[1] if graybox_sources else None
    scene_uuid = graybox_scene_uuid(graybox_scene)
    source_checks = development_source_checks(workspace, graybox, graybox_sources=graybox_sources)
    if graybox_scene:
        metadata_path = graybox_scene.relative_to(workspace).as_posix() + ".meta"
        source_checks.append(("灰盒入口场景 UUID 有效", bool(scene_uuid), metadata_path))
    main_agent_review(attempt / "main-review-development.json", development_task_id, "开发 Agent", [
        ("开发结果摘要存在", bool(result["summary"].strip()), "result.json"),
        *source_checks,
        ("已批准 UI 已传入工程", graybox or not row["design"] or (workspace / "production-input" / ("approved-ui" + Path(row["design"]).suffix.lower())).is_file(), "production-input/approved-ui"),
        ("开发 Agent 交接合同已传入工程", development_handoff.is_file(), "production-input/DEVELOPMENT-HANDOFF.md"),
        ("批准 UI 完整页面已传入工程", graybox or not row["design"] or has_files(workspace / "production-input" / "approved-ui-screens"), "production-input/approved-ui-screens"),
        ("已批准美术包已传入工程", not production_manifest["assets"] or (workspace / "production-input" / "art-assets").is_dir(), "production-input/art-assets"),
        ("正式素材已逐项记录并通过接入验收", asset_usage["passed"], "art-usage-validation.json"),
    ], "工程源码、场景和固定输入齐全，可以进入 Cocos 构建。")
    update(job, "build", "正在检查玩法回归脚本并构建 Cocos Web 试玩版。")
    regression_plan = None
    regression_report = {"schema": 1, "build": attempt.name, "mode": mode, "levelVersion": level_version}
    if regression_marker.is_file():
        try:
            regression_plan = gameplay_qa.load_plan(regression_file)
            configured_levels = (read_json(level_source / "level-plan.json") or {}).get("levels", [])
            level_ids = {str(level["id"]) for level in configured_levels if isinstance(level, dict) and "id" in level}
            for outcome in gameplay_qa.OUTCOMES:
                route = regression_plan[outcome]
                if route["level"] not in level_ids:
                    raise ValueError(f"{outcome} 引用的关卡不在已批准关卡方案中。")
                if regression_baseline:
                    baseline_route = regression_baseline["plan"][outcome]
                    if any(route[field] != baseline_route[field] for field in ("seed", "level")):
                        raise ValueError(f"{outcome} 的关卡或种子偏离已批准的灰盒基线 {regression_baseline['build']}。")
        except (OSError, ValueError) as error:
            note = f"玩法回归脚本无效：{gameplay_qa.PLAN_FILES[mode]}。{error}"
            write_json(qa / "gameplay-regression.json", {**regression_report, "status": "failed", "errors": [note]})
            save_review(row, "返工", note, defects=[note])
            raise gameplay_qa.GameplayRegressionError(note) from error
        write_json(attempt / "gameplay-regression-plan.json", regression_plan)
        regression_report.update(status="pending", planSha256=gameplay_qa.plan_digest(regression_plan),
                                 levelSha256=level_hash, baselineBuild=regression_baseline["build"] if regression_baseline else None)
    else:
        regression_report.update(status="not_configured")
    write_json(qa / "gameplay-regression.json", regression_report)
    build_options = f"platform=web-mobile;debug=false;buildPath={output.as_posix()};outputName=game"
    if graybox:
        build_options += f";startScene={scene_uuid};useSplashScreen=false"
    run_command(
        [row["cocos"], "--project", str(workspace), "--build", build_options],
        workspace, attempt / "cocos.log", 900, valid=(0, 36),
    )
    if not (output / "game" / "index.html").is_file():
        raise RuntimeError("未找到本轮 Cocos Web 构建入口。")
    if graybox:
        settings = read_json(output / "game" / "src" / "settings.json") or {}
        expected_scene = "db://" + graybox_scene.relative_to(workspace).as_posix()
        if settings.get("launch", {}).get("launchScene") != expected_scene:
            raise RuntimeError(f"灰盒 Web 构建启动场景有误，应为 {expected_scene}。")
    record_run(row, "build", "Cocos Web 试玩构建已生成。", "passed")
    create_assignment(
        qa / "qa-assignment.json", f"{row['id']}:qa:build-{row['attempt']:03d}", "QA Agent",
        ["当前 Web 构建", "开发结果", "批准 UI 定稿", "开发 Agent 交接合同", "验收条件"],
        ["test.log", "preview.png", "preview-9x16.png", "preview-gameplay.png", "preview-interaction.png", "preview.webm", "visual-fidelity-start.json", "visual-fidelity-gameplay.json", "visual-fidelity.json", "review.json", *gameplay_qa.EVIDENCE],
        ["页面可以加载", "画布可见", "长屏与标准 9:16 均可显示", "430×850 连续录制至少 45 秒", "点击首页开始/继续后进入游戏页且仍可运行", "启动无 JavaScript 异常", "首页和游戏页分别与批准 UI 达到 90% 且无关键布局缺陷", "证据绑定当前构建"],
    )
    update(job, "test", "正在检查浏览器能否加载游戏画布。")
    url = f"http://127.0.0.1:{PLAY_PORT}/play/{job}/{row['attempt']}/index.html"
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            recording = qa / "recordings"
            recording.mkdir(exist_ok=True)
            context = browser.new_context(viewport={"width": 430, "height": 850}, record_video_dir=str(recording))
            page = context.new_page()
            qa_recording_started = time.monotonic()
            errors = []
            gameplay_qa.monitor_page(page, url, errors)
            response = page.goto(url, wait_until="load", timeout=60000)
            if not response or not response.ok:
                raise RuntimeError("试玩页面加载失败。")
            page.locator("canvas").first.wait_for(state="visible", timeout=30000)
            # A visible canvas may still be the uniform Cocos loading frame. Wait
            # for actual pixels before capturing or clicking the home page.
            wait_for_rendered_screenshot(page, qa / "preview.png")
            canvas = page.locator("canvas").first
            enter_gameplay_from_start_page(
                page, canvas, qa / "preview.png", qa / "preview-gameplay.png",
                click_points=GRAYBOX_START_CLICK_POINTS if graybox else QA_START_CLICK_POINTS,
            )
            remaining_ms = max(
                0, int((QA_RECORDING_SECONDS - (time.monotonic() - qa_recording_started)) * 1000),
            )
            if remaining_ms:
                page.wait_for_timeout(remaining_ms)
            page.screenshot(path=qa / "preview-gameplay.png")
            page.screenshot(path=qa / "preview-interaction.png")
            if errors:
                (qa / "test.log").write_text("\n".join(errors), encoding="utf-8")
                raise RuntimeError("试玩页面启动或资源加载异常，详情见 test.log。")
        finally:
            try:
                if 'context' in locals():
                    context.close()
                    if 'page' in locals() and page.video:
                        page.video.save_as(str(qa / "preview.webm"))
                        page.video.delete()
            finally:
                browser.close()
    recording_seconds = video_duration_seconds(qa / "preview.webm")
    if recording_seconds is None:
        (qa / "test.log").write_text(
            "QA 录像已生成，但无法读取实际时长；为避免短片段误通过，已阻断验收。\n",
            encoding="utf-8",
        )
        raise RuntimeError("无法校验 QA 录像实际时长，详情见 test.log。")
    if recording_seconds < QA_RECORDING_SECONDS:
        (qa / "test.log").write_text(
            f"QA 录像仅 {recording_seconds:.3f} 秒，短于要求的 {QA_RECORDING_SECONDS} 秒，已阻断验收。\n",
            encoding="utf-8",
        )
        raise RuntimeError("QA 录像时长不足，详情见 test.log。")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            context_9x16 = browser.new_context(viewport={"width": 430, "height": 764})
            page_9x16 = context_9x16.new_page()
            errors_9x16 = []
            gameplay_qa.monitor_page(page_9x16, url, errors_9x16)
            response = page_9x16.goto(url, wait_until="load", timeout=60000)
            if not response or not response.ok:
                raise RuntimeError("9:16 试玩页面加载失败。")
            page_9x16.locator("canvas").first.wait_for(state="visible", timeout=30000)
            wait_for_rendered_screenshot(page_9x16, qa / "preview-9x16.png")
            if errors_9x16:
                (qa / "test.log").write_text("\n".join(errors_9x16), encoding="utf-8")
                raise RuntimeError("9:16 试玩页面启动或资源加载异常，详情见 test.log。")
        finally:
            try:
                if 'context_9x16' in locals():
                    context_9x16.close()
            finally:
                browser.close()
    regression_note = "本轮沿用旧版开发结果，尚无自动玩法回归。"
    if regression_plan:
        update(job, "test", "正在回放核心操作，并验证真实胜利和失败结算。")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                cases = gameplay_qa.run_routes(browser, url, regression_plan, qa)
            finally:
                browser.close()
        defects = [f"{outcome} 第 {len(case['steps'])} 步：" + "；".join(case["errors"])
                   for outcome, case in cases.items() if not case["passed"]]
        regression_report.update(status="failed" if defects else "passed", cases=cases)
        write_json(qa / "gameplay-regression.json", regression_report)
        if defects:
            note = "玩法回归失败：" + "\n".join(defects)
            (qa / "test.log").write_text(note + "\n", encoding="utf-8")
            save_review(row, "返工", "核心玩法回归未通过。", defects=defects, recording_seconds=recording_seconds)
            raise gameplay_qa.GameplayRegressionError(note)
        require_gameplay_regression(row)
        regression_note = "玩法回归通过：实际输入、局内状态变化、胜利及失败结算均通过。"
    if not qa_requires_ui_fidelity(row):
        visual_fidelity = {
            "schema": 1,
            "threshold": None,
            "score": None,
            "passed": True,
            "skipped": True,
            "summary": "快速原型模式不执行正式 UI 视觉一致性评分。",
            "criticalDefects": [],
        }
        write_json(qa / "visual-fidelity.json", visual_fidelity)
        (qa / "test.log").write_text(
            f"通过：430×850 实际录像 {recording_seconds:.3f} 秒（要求至少 {QA_RECORDING_SECONDS} 秒）；"
            f"标准 430×764（9:16）稳定观察 {QA_STABLE_CAPTURE_SECONDS} 秒；"
            "均未捕获 JS 或 console.error 资源异常。\n"
            "快速原型 QA：已验证加载、画布、开始按钮、进入游戏页和双视口稳定性；"
            "不要求批准 UI，也不执行双页面 90% 视觉一致性评分。\n"
            "完整规则、操作手感和数值仍需按灰盒验收项进行人工试玩。\n"
            + regression_note + "\n",
            encoding="utf-8",
        )
        save_review(
            row, "待用户决策", result["summary"], defects=[],
            retest=["用户试玩核心规则", "核对灰盒验收项和操作手感"],
            visual_fidelity=visual_fidelity,
            recording_seconds=recording_seconds,
        )
        record_run(
            row, "test", "QA Agent 已完成快速原型启动、基础交互和双视口检查。",
            "passed", visualFidelitySkipped=True,
        )
        update(job, "main_review_qa", "快速原型 QA 证据已交付，主 Agent 正在复核当前构建。")
        main_agent_review(
            qa / "main-review-qa.json",
            f"{row['id']}:qa:build-{row['attempt']:03d}",
            "QA Agent",
            [
                ("启动测试报告存在", (qa / "test.log").is_file(), "test.log"),
                ("启动截图存在", (qa / "preview.png").is_file(), "preview.png"),
                ("标准 9:16 启动截图存在", (qa / "preview-9x16.png").is_file(), "preview-9x16.png"),
                ("进入游戏页后的截图存在", (qa / "preview-gameplay.png").is_file(), "preview-gameplay.png"),
                ("基础交互后兼容截图存在", (qa / "preview-interaction.png").is_file(), "preview-interaction.png"),
                ("启动录像存在", (qa / "preview.webm").is_file(), "preview.webm"),
                (f"长屏实际录像达到 {QA_RECORDING_SECONDS} 秒", recording_seconds >= QA_RECORDING_SECONDS, "preview.webm"),
                ("结构化验收报告存在", (qa / "review.json").is_file(), "review.json"),
                *([("核心操作及胜负回放已通过", regression_report["status"] == "passed", "gameplay-regression.json")] if regression_plan else []),
                ("可试玩入口存在", (output / "game" / "index.html").is_file(), "07_builds/.../index.html"),
            ],
            "快速原型构建入口、双尺寸启动和进入游戏页检查均已通过；正式 UI 视觉评分不适用。",
        )
        update(job, "main_review_qa", "快速原型 QA 已通过，正在提交并推送 Git 版本。")
        commit_project_version(row, result["summary"])
        update(job, "review", result["summary"])
        return
    approved_start = folder / "approved-ui-screens" / "start.png"
    approved_gameplay = folder / "approved-ui-screens" / "gameplay.png"
    if not approved_start.is_file() and row["design"]:
        approved_start = Path(row["design"])
    if not approved_gameplay.is_file() and row["design"]:
        approved_gameplay = Path(row["design"])
    if not approved_start.is_file() or not approved_gameplay.is_file():
        raise RuntimeError("QA 缺少首页或游戏页批准 UI 定稿，无法执行双页面 90% 视觉一致性验收。")
    start_fidelity = review_ui_visual_fidelity(
        approved_start, qa / "preview.png", qa, workspace, "visual-fidelity-start",
    )
    gameplay_fidelity = review_ui_visual_fidelity(
        approved_gameplay, qa / "preview-gameplay.png", qa, workspace, "visual-fidelity-gameplay",
    )
    visual_fidelity = combine_ui_page_fidelity({
        "首页": start_fidelity,
        "游戏页": gameplay_fidelity,
    })
    write_json(qa / "visual-fidelity.json", visual_fidelity)
    visual_defects = list(visual_fidelity.get("criticalDefects", []))
    if not visual_fidelity["passed"] and not visual_defects:
        visual_defects.append(
            f"UI 视觉一致性 {visual_fidelity['score']}%，低于 {UI_FIDELITY_THRESHOLD}% 门槛。"
        )
    visual_line = (
        f"UI 视觉一致性：{visual_fidelity['summary']}；每页门槛 {UI_FIDELITY_THRESHOLD}%，"
        f"综合结果：{'通过' if visual_fidelity['passed'] else '不通过'}。"
    )
    (qa / "test.log").write_text(
        f"通过：430×850 实际录像 {recording_seconds:.3f} 秒（要求至少 {QA_RECORDING_SECONDS} 秒）；标准 430×764（9:16）稳定观察 {QA_STABLE_CAPTURE_SECONDS} 秒；均未捕获 JS 或 console.error 资源异常。\n"
        + visual_line + "\n" + regression_note + "\n"
        + "覆盖范围：启动、双视口、首页开始/继续点击，以及首页和游戏页分别与批准 UI 的同尺寸视觉比对。完整核心玩法、动效和声音仍需人工试玩。\n",
        encoding="utf-8",
    )
    save_review(
        row, "待用户决策" if visual_fidelity["passed"] else "返工",
        result["summary"], defects=visual_defects,
        retest=["修正 UI 布局后重新构建", "重新执行同尺寸视觉一致性验收"],
        visual_fidelity=visual_fidelity,
        recording_seconds=recording_seconds,
    )
    record_run(
        row, "test", "QA Agent 已完成启动、基础交互和 UI 视觉一致性检查并提交证据。",
        "passed" if visual_fidelity["passed"] else "failed",
        visualFidelity=visual_fidelity["score"],
    )
    update(job, "main_review_qa", "QA Agent 已交付证据，主 Agent 正在复核当前构建。")
    main_agent_review(qa / "main-review-qa.json", f"{row['id']}:qa:build-{row['attempt']:03d}", "QA Agent", [
        ("启动测试报告存在", (qa / "test.log").is_file(), "test.log"),
        ("启动截图存在", (qa / "preview.png").is_file(), "preview.png"),
        ("标准 9:16 启动截图存在", (qa / "preview-9x16.png").is_file(), "preview-9x16.png"),
        ("进入游戏页后的截图存在", (qa / "preview-gameplay.png").is_file(), "preview-gameplay.png"),
        ("基础交互后兼容截图存在", (qa / "preview-interaction.png").is_file(), "preview-interaction.png"),
        ("启动录像存在", (qa / "preview.webm").is_file(), "preview.webm"),
        (f"长屏实际录像达到 {QA_RECORDING_SECONDS} 秒", recording_seconds >= QA_RECORDING_SECONDS, "preview.webm"),
        (f"首页与批准 UI 的视觉一致性达到 {UI_FIDELITY_THRESHOLD}% 且无关键布局缺陷", start_fidelity["passed"], "visual-fidelity-start.json"),
        (f"游戏页与批准 UI 的视觉一致性达到 {UI_FIDELITY_THRESHOLD}% 且无关键布局缺陷", gameplay_fidelity["passed"], "visual-fidelity-gameplay.json"),
        ("双页面视觉一致性综合验收通过", visual_fidelity["passed"], "visual-fidelity.json"),
        ("首页视觉一致性报告存在", (qa / "visual-fidelity-start.json").is_file(), "visual-fidelity-start.json"),
        ("游戏页视觉一致性报告存在", (qa / "visual-fidelity-gameplay.json").is_file(), "visual-fidelity-gameplay.json"),
        ("视觉一致性结构化报告存在", (qa / "visual-fidelity.json").is_file(), "visual-fidelity.json"),
        ("结构化验收报告存在", (qa / "review.json").is_file(), "review.json"),
        *([("核心操作及胜负回放已通过", regression_report["status"] == "passed", "gameplay-regression.json")] if regression_plan else []),
        ("可试玩入口存在", (output / "game" / "index.html").is_file(), "07_builds/.../index.html"),
    ], f"构建入口、双尺寸启动检查和 UI 视觉一致性均已通过；视觉得分 {visual_fidelity['score']}%，可以提交用户最终试玩。")
    update(job, "main_review_qa", f"构建启动与 UI 视觉验收已通过（{visual_fidelity['score']}%），正在提交并推送 Git 版本。")
    commit_project_version(row, result["summary"])
    update(job, "review", result["summary"])


def worker():
    while True:
        try:
            with closing(connect()) as db:
                row = db.execute("SELECT * FROM jobs WHERE status IN ('level_queued','ui_queued','ui_pages_queued','production_queued','asset_repair_queued','queued') ORDER BY rowid LIMIT 1").fetchone()
        except Exception as error:
            # A transient SQLite/read failure must not permanently kill the
            # only background worker and leave later approvals queued forever.
            print(f"Worker queue read failed; retrying: {error}", flush=True)
            time.sleep(0.5)
            continue
        if not row:
            try:
                with closing(connect()) as db:
                    terminal_rows = db.execute(
                        "SELECT * FROM jobs WHERE status IN ('blocked','review','done') ORDER BY rowid"
                    ).fetchall()
                for terminal_row in terminal_rows:
                    if development_change_queue_path(terminal_row).is_file():
                        schedule_pending_development_change(terminal_row["id"])
                        break
            except Exception as error:
                print(f"Pending development queue recovery failed; retrying: {error}", flush=True)
            time.sleep(0.5)
            continue
        job_id = row["id"]
        with TASK_PROCESS_LOCK:
            CANCELLED_TASKS.discard(job_id)
        TASK_CONTEXT.job_id = job_id
        task_cancelled = False
        try:
            with closing(connect()) as db:
                current = db.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not current or current["status"] != row["status"]:
                continue
            if row["status"] == "level_queued":
                produce_level_design(row)
            elif row["status"] == "ui_queued":
                produce_ui(row)
            elif row["status"] == "ui_pages_queued":
                produce_ui_pages(row)
            elif row["status"] == "production_queued":
                produce_assets(row)
            elif row["status"] == "asset_repair_queued":
                repair_asset(row)
            else:
                missing = missing_development_stage(row)
                if missing:
                    note = (
                        "检测到当前 PRD 缺少已验收的关卡方案，已退回关卡策划；通过后才会依次进入 UI、素材和开发。"
                        if missing == "level_queued" else
                        "检测到完整制作流程缺少已批准 UI，已退回 UI 设计，完成后才能进入开发。"
                        if missing == "ui_queued" else
                        "检测到完整制作流程缺少已批准素材，已退回素材制作，确认后才能进入开发。"
                    )
                    set_job_status(row["id"], missing, note)
                else:
                    produce(row)
        except TaskCancelled:
            # The stop endpoint already recorded and archived this deliberate stop.
            task_cancelled = True
        except Exception as error:
            if is_database_locked_error(error):
                # Approval requests can briefly hold the write lock while the
                # worker notices the newly queued row. Treat that as a retry,
                # not as a failed game build.
                restored = False
                for _ in range(3):
                    try:
                        with closing(connect()) as db, db:
                            db.execute(
                                "UPDATE jobs SET status=?,note=? WHERE id=?",
                                (row["status"], row["note"], row["id"]),
                            )
                        restored = True
                        break
                    except sqlite3.OperationalError as retry_error:
                        if not is_database_locked_error(retry_error):
                            raise
                        time.sleep(0.5)
                if restored:
                    time.sleep(0.5)
                    continue
            with closing(connect()) as db:
                current = db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone()
                status = current["status"]
            if status in ("asset_repair_queued", "asset_repair"):
                version = approved_ui_version(row) or current_ui_version(row) or "unknown"
                request = read_json(asset_repair_queue_path(row, version)) or {}
                asset_id = str(request.get("assetId", "asset"))
                repair_method = str(request.get("repairMethod", "auto"))
                append_conversation(
                    row, "asset", version, asset_id, "agent",
                    "单素材返修未通过 UI 素材 QA：" + str(error)
                    + "。候选图已保留为诊断证据，正式素材没有被覆盖；请按缺陷重新返修。",
                    "revision_failed", repair_method=repair_method,
                )
            elif status == "asset_qa":
                version = approved_ui_version(row) or current_ui_version(row) or "unknown"
                append_conversation(
                    row, "production", version, "ui-asset-qa", "agent",
                    "UI 素材 QA 未通过：" + str(error)
                    + "。动画、音效和开发均未启动，请按 QA 返修目标退回素材制作。",
                    "qa_failed",
                )
            failure = {
                "schema": 1,
                "job_id": row["id"],
                "build": f"build-{row['attempt']:03d}",
                "failed_at": now_iso(),
                "stage": status,
                "role": STAGE_ROLES.get(status, "主 Agent"),
                "type": type(error).__name__,
                "message": str(error),
                "retryable": (
                    isinstance(error, subprocess.TimeoutExpired) and status in ("develop", "build", "test")
                ) or (status in ("build", "test") and isinstance(error, RuntimeError)),
                "fix_action": (
                    "系统会按 QA repairTargets 自动返修一次并重新执行五页素材验收。"
                    if status == "asset_qa" else
                    "核对列出的素材及其实际 PNG，修正后继续素材制作。"
                    if isinstance(error, ArtDeliveryValidationError) else
                    "浏览器验收缓存不会再复制；请重新安排开发。"
                    if status == "develop" and "Permission denied" in str(error) and "validation" in str(error) else
                    "查看本轮日志；工作台将自动创建一个修复构建。"
                    if status in ("develop", "build", "test") else
                    "检查 Codex 登录、模板、素材和本机路径后重新安排。"
                ),
            }
            if status in ("ui_queued", "ui_design", "ui_pages_queued", "ui_pages_design", "main_review_ui"):
                ui_runs = sorted((Path(row["root"]) / "10_runs" / "ui").glob("v*.*"))
                failure_run = ui_runs[-1] if ui_runs else Path(row["root"]) / "10_runs" / "ui" / "unknown"
                write_json(failure_run / "failure.json", failure)
            elif status in ("production_queued", "art_design", "asset_qa", "main_review_art", "motion_design", "main_review_motion", "audio_design", "main_review_audio", "asset_repair_queued", "asset_repair"):
                version = approved_ui_version(row) or current_ui_version(row) or "unknown"
                write_json(production_run_path(row, version) / "failure.json", failure)
            else:
                write_json(folders(row)[0] / "failure.json", failure)
                record_run(row, status, str(error), "failed", failure=failure)
            qa_auto_repair_scheduled = False
            auto_repair_block_reason = ""
            if status == "asset_qa":
                version = approved_ui_version(row) or current_ui_version(row) or "unknown"
                run = production_run_path(row, version)
                report = read_json(Path(row["root"]) / "03_assets" / version / "qa" / "ui-asset-qa.json")
                marker = run / "ui-asset-qa-auto-repair.json"
                marker_data = read_json(marker)
                report_fingerprint = ui_asset_qa_fingerprint(report)
                marker_fingerprint = str((marker_data or {}).get("qaFingerprint", "")).strip()
                report_gate_signature = ui_asset_qa_gate_signature(report)
                marker_gate_signature = str((marker_data or {}).get("qaGateSignature", "")).strip()
                marker_attempts = int((marker_data or {}).get("attempts", 0) or 0)
                auto_repair_block_reason = ui_asset_qa_auto_repair_block_reason(
                    report, marker_data,
                )
                if (isinstance(report, dict) and report.get("passed") is False
                        and isinstance(report.get("repairTargets"), list)
                        and report.get("repairTargets")
                        and not auto_repair_block_reason
                        and report_fingerprint != marker_fingerprint
                        and report_gate_signature != marker_gate_signature):
                    _, _, archive, request = queue_ui_asset_qa_repair(
                        row, report, source_stage="asset_qa", automatic=True,
                    )
                    write_json(marker, {
                        "schema": 1, "attempts": marker_attempts + 1, "queuedAt": now_iso(),
                        "maxAttempts": UI_ASSET_QA_AUTO_REPAIR_MAX_ATTEMPTS,
                        "maxTargets": UI_ASSET_QA_AUTO_REPAIR_MAX_TARGETS,
                        "qaFingerprint": request["qaFingerprint"],
                        "qaGateSignature": request["qaGateSignature"],
                        "request": archive.relative_to(run).as_posix() + "/request.json",
                        "targetCount": len(request["repairTargets"]),
                    })
                    note = (
                        f"UI 素材 QA 未通过，已按 {len(request['repairTargets'])} 个指定目标自动返修；"
                        "其余素材保持不变，完成后自动重跑五页 QA。"
                    )
                    with closing(connect()) as db, db:
                        db.execute(
                            "UPDATE jobs SET status='production_queued',note=? WHERE id=?",
                            (note, row["id"]),
                        )
                        db.execute(
                            "INSERT INTO events VALUES (?,?,?,?)",
                            (row["id"], time.time(), "production_queued", note),
                        )
                        refresh_project_archive(db, row["id"])
                        scheduled_row = db.execute(
                            "SELECT * FROM jobs WHERE id=?", (row["id"],)
                        ).fetchone()
                    append_conversation(
                        row, "production", version, "ui-asset-qa", "agent",
                        note + " 若本次复验仍未通过，系统会停止并保留新报告供你决定。",
                        "qa_auto_repair_queued",
                    )
                    save_project(scheduled_row)
                    qa_auto_repair_scheduled = True
            # One automatic repair for build/browser failures. Setup failures stay visible.
            if qa_auto_repair_scheduled:
                pass
            elif failure["retryable"] and row["auto_retries"] == 0:
                attempt, workspace, _, qa = folders(row)
                name = {"develop": "codex.log", "build": "cocos.log", "test": "test.log"}[status]
                log = (qa if status == "test" else attempt) / name
                detail = ""
                if log.is_file():
                    with log.open("rb") as source:
                        source.seek(max(0, log.stat().st_size - 6000))
                        detail = source.read().decode("utf-8", errors="replace")
                with closing(connect()) as db, db:
                    note = "自动安排一次修复与复测。"
                    db.execute("UPDATE jobs SET attempt=attempt+1, auto_retries=1, feedback=?, project=?, status='queued', note=? WHERE id=?",
                               (row["feedback"] + "\n" + str(error) + "\n" + detail,
                                str(workspace), note, row["id"]))
                    db.execute("INSERT INTO events VALUES (?,?,?,?)", (row["id"], time.time(), "queued", note))
                    refresh_project_archive(db, row["id"])
            else:
                note = public_failure_note(status, error)
                if status == "asset_qa" and auto_repair_block_reason:
                    if auto_repair_block_reason == "attempt_limit":
                        note = (
                            "UI 素材 QA 未通过；本 UI 版本已经自动返修一次，平台已停止循环。"
                            "请对具体素材提交明确修改意见，或调整 UI 后生成新版本。"
                        )
                    elif auto_repair_block_reason == "too_many_targets":
                        note = (
                            f"UI 素材 QA 未通过，涉及的关键素材超过 "
                            f"{UI_ASSET_QA_AUTO_REPAIR_MAX_TARGETS} 个。平台未整批重做，请先人工确认返修范围。"
                        )
                    elif auto_repair_block_reason == "minor_only":
                        note = (
                            "UI 素材 QA 只记录到 minor 问题，平台未触发自动生成。"
                            "请人工确认是否接受，或对具体素材提交修改意见。"
                        )
                    failure["fix_action"] = note
                    write_json(production_run_path(row, version) / "failure.json", failure)
                if status in ("level_queued", "level_design", "main_review_level", "ui_queued", "ui_design", "ui_pages_queued", "ui_pages_design", "main_review_ui", "production_queued", "art_design", "asset_qa", "main_review_art", "motion_design", "main_review_motion", "audio_design", "main_review_audio", "asset_repair_queued", "asset_repair"):
                    set_job_status(row["id"], "blocked", note)
                else:
                    update(row["id"], "blocked", note)
        finally:
            with TASK_PROCESS_LOCK:
                process = ACTIVE_TASK_PROCESSES.pop(job_id, None)
                CANCELLED_TASKS.discard(job_id)
            if process and process.poll() is None:
                terminate_process_tree(process)
            if getattr(TASK_CONTEXT, "job_id", None) == job_id:
                del TASK_CONTEXT.job_id
            if not task_cancelled:
                schedule_pending_development_change(job_id)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB), **kwargs)

    def end_headers(self):
        if urlsplit(self.path).path in ("/", "/index.html", "/demo.html", "/game-config-editor.html"):
            self.send_header("Cache-Control", "no-store, max-age=0")
        super().end_headers()

    def reply(self, data, status=200):
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def translate_path(self, path):
        parts = unquote(urlsplit(path).path).strip("/").split("/")
        if len(parts) >= 5 and parts[0] == "production-audio":
            _, job, version, folder, *relative = parts
            if (len(job) == 32 and all(c in "0123456789abcdef" for c in job)
                    and re.fullmatch(r"v\d+\.\d+", version) and folder == "clips" and relative):
                with closing(connect()) as db:
                    row = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
                if row:
                    base = (Path(row["root"]) / "05_audio" / version / "clips").resolve()
                    target = base.joinpath(*relative).resolve()
                    if (target.is_relative_to(base) and target.is_file()
                            and target.suffix.lower() in AUDIO_SUFFIXES):
                        return str(target)
            return str(WEB / "missing")
        if len(parts) == 4 and parts[0] == "production-showcase":
            _, job, version, name = parts
            if (len(job) == 32 and all(c in "0123456789abcdef" for c in job)
                    and re.fullmatch(r"v\d+\.\d+", version)
                    and name in ("asset-overview.png", "nine-slice-preview.png")):
                with closing(connect()) as db:
                    row = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
                if row:
                    base = (Path(row["root"]) / "03_assets" / version / "showcase").resolve()
                    target = (base / name).resolve()
                    if target.is_relative_to(base) and target.is_file():
                        return str(target)
            return str(WEB / "missing")
        if len(parts) >= 5 and parts[0] == "production-asset":
            _, job, version, kind, *relative = parts
            if (len(job) == 32 and all(c in "0123456789abcdef" for c in job)
                    and re.fullmatch(r"v\d+\.\d+", version) and kind in ("art", "motion")):
                with closing(connect()) as db:
                    row = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
                if row:
                    root = Path(row["root"]).resolve()
                    base = (root / "03_assets" / version / "production" if kind == "art"
                            else root / "04_motion" / version / "frames").resolve()
                    target = base.joinpath(*relative).resolve()
                    if (target.is_relative_to(base) and target.is_file()
                            and target.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif")):
                        return str(target)
            return str(WEB / "missing")
        if len(parts) == 4 and parts[0] == "level":
            _, job, version, name = parts
            if (len(job) == 32 and all(c in "0123456789abcdef" for c in job)
                    and re.fullmatch(r"v\d+\.\d+", version)
                    and name in ("LEVEL-DESIGN.md", "level-plan.json")):
                with closing(connect()) as db:
                    row = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
                if row:
                    base = (Path(row["root"]) / "01_product" / "levels" / version).resolve()
                    target = (base / name).resolve()
                    if target.is_relative_to(base) and target.is_file():
                        return str(target)
            return str(WEB / "missing")
        if len(parts) == 4 and parts[0] == "production-qa":
            _, job, version, name = parts
            if (len(job) == 32 and all(c in "0123456789abcdef" for c in job)
                    and re.fullmatch(r"v\d+\.\d+", version) and name in UI_ASSET_QA_PAGES):
                with closing(connect()) as db:
                    row = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
                if row:
                    base = (Path(row["root"]) / "03_assets" / version / "qa" / "assembly").resolve()
                    target = (base / name).resolve()
                    if target.is_relative_to(base) and target.is_file():
                        return str(target)
            return str(WEB / "missing")
        if len(parts) == 4 and parts[0] == "production":
            _, job, version, name = parts
            allowed = {
                "nine-slice-analysis.json": ("03_assets", "production", "nine-slice-analysis.json"),
                "required-assets.json": ("03_assets", "production", "required-assets.json"),
                "art-report.md": ("03_assets", "production", "art-report.md"),
                "ui-asset-qa.json": ("03_assets", "qa", "ui-asset-qa.json"),
                "motion-report.md": ("04_motion", "motion-report.md"),
                "motion-spec.json": ("04_motion", "motion-spec.json"),
                "audio-report.md": ("05_audio", "audio-report.md"),
                "audio-events.json": ("05_audio", "audio-events.json"),
                "audio-library-selection.json": ("05_audio", "audio-library-selection.json"),
                "production-summary.json": ("10_runs", "production-summary.json"),
                "art.log": ("10_runs", "art.log"),
                "motion.log": ("10_runs", "motion.log"),
                "audio.log": ("10_runs", "audio.log"),
                "art-assignment.json": ("10_runs", "art-assignment.json"),
                "art-main-review.json": ("10_runs", "art-main-review.json"),
                "ui-asset-qa-assignment.json": ("10_runs", "ui-asset-qa-assignment.json"),
                "ui-asset-qa.log": ("10_runs", "ui-asset-qa.log"),
                "motion-assignment.json": ("10_runs", "motion-assignment.json"),
                "motion-main-review.json": ("10_runs", "motion-main-review.json"),
                "audio-assignment.json": ("10_runs", "audio-assignment.json"),
                "audio-main-review.json": ("10_runs", "audio-main-review.json"),
            }
            if (len(job) == 32 and all(c in "0123456789abcdef" for c in job)
                    and re.fullmatch(r"v\d+\.\d+", version) and name in allowed):
                with closing(connect()) as db:
                    row = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
                if row:
                    root = Path(row["root"]).resolve()
                    kind, *relative = allowed[name]
                    if kind == "03_assets":
                        target = root / kind / version / relative[0] / relative[1]
                    elif kind in ("04_motion", "05_audio"):
                        target = root / kind / version / relative[0]
                    else:
                        target = root / kind / "production" / version / relative[0]
                    if target.resolve().is_relative_to(root) and target.is_file():
                        return str(target)
            return str(WEB / "missing")
        if len(parts) >= 4 and parts[0] == "ui":
            _, job, version, *relative = parts
            if (len(job) == 32 and all(c in "0123456789abcdef" for c in job)
                    and re.fullmatch(r"v\d+\.\d+", version)):
                with closing(connect()) as db:
                    row = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
                if row:
                    base = (Path(row["root"]) / "02_ui" / version).resolve()
                    if relative == ["ui-preview.png"]:
                        candidates = [base / "screens" / "gameplay.png", base / "screens" / "ui-reference.png",
                                      *sorted((base / "screens").glob("ui-reference.*")),
                                      base / "screens" / "ui-preview.png", *sorted((base / "screens").glob("approved-ui.*"))]
                        target = next((item for item in candidates if item.is_file()), None)
                    elif (len(relative) == 2 and relative[0] == "screens"
                          and Path(relative[1]).suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")):
                        target = base / "screens" / relative[1]
                    elif relative in ([name] for name in ("reference-brief.md", "page-map.md", "asset-plan.md", "required-assets.json", "handoff.md", "reference-assignment.json", "reference-main-review.json", "pages-assignment.json", "main-review.json")):
                        target = base / relative[0]
                    elif relative and relative[0] == "assets":
                        target = base.joinpath(*relative)
                    else:
                        target = None
                    if target and target.resolve().is_relative_to(base) and target.is_file():
                        return str(target)
            return str(WEB / "missing")
        if len(parts) == 5 and parts[0] == "ui-progress":
            _, job, version, folder, name = parts
            if (len(job) == 32 and all(c in "0123456789abcdef" for c in job)
                    and re.fullmatch(r"v\d+\.\d+", version) and folder == "screens"
                    and Path(name).name == name and Path(name).suffix.lower() in UI_IMAGE_SUFFIXES):
                with closing(connect()) as db:
                    row = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
                if row:
                    base = (Path(row["root"]) / "10_runs" / "ui" / version / "pages-workspace" / "screens").resolve()
                    target = (base / name).resolve()
                    if target.is_relative_to(base) and target.is_file():
                        return str(target)
            return str(WEB / "missing")
        if len(parts) >= 4 and parts[0] in ("play", "artifact"):
            kind, job, attempt, *relative = parts
            if len(job) == 32 and all(c in "0123456789abcdef" for c in job) and attempt.isdecimal():
                with closing(connect()) as db:
                    row = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
                if not row or not 1 <= int(attempt) <= row["attempt"]:
                    return str(WEB / "missing")
                run, _, build, qa = folders({**dict(row), "attempt": int(attempt)})
                if kind == "play":
                    base = build / "game"
                elif relative in ([name] for name in QA_ARTIFACTS):
                    base = qa
                elif relative in ([name] for name in RUN_ARTIFACTS):
                    base = run
                else:
                    return str(WEB / "missing")
                target = base.joinpath(*relative).resolve()
                if target.is_relative_to(base.resolve()) and target.is_file():
                    return str(target)
            return str(WEB / "missing")
        return super().translate_path(path)

    def list_directory(self, path):
        self.send_error(404)

    def do_GET(self):
        if self.headers.get("Host") not in {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}:
            return self.send_error(403)
        if self.path.startswith("/play/"):
            return self.send_error(404)
        if self.path == "/api/marketing":
            with closing(connect()) as db, db:
                return self.reply(marketing_payload(db))
        if self.path == "/api/jobs":
            with closing(connect()) as db:
                rows = []
                for row in db.execute("SELECT * FROM jobs ORDER BY rowid DESC"):
                    item = {key: row[key] for key in ("id","title","brief","status","note","attempt","root")}
                    item["history"] = [dict(event) for event in db.execute(
                        "SELECT time,status,note FROM events WHERE job=? ORDER BY rowid", (row["id"],))]
                    run, engine, build, qa = folders(row)
                    item["cocosProject"] = str(engine)
                    item["files"] = [name for folder, names in ((qa, QA_ARTIFACTS),
                                         (run, RUN_ARTIFACTS)) for name in names
                                     if (folder / name).is_file()]
                    item["playable"] = (
                        f"http://127.0.0.1:{PLAY_PORT}/play/{row['id']}/{row['attempt']}/index.html"
                        if (build / "game" / "index.html").is_file() else None
                    )
                    item["attempts"] = [
                        attempt_summary(row, number)
                        for number in reversed(development_attempt_numbers(row))
                    ]
                    item["activeTask"] = active_task_payload(row, item["history"], item["attempts"][0])
                    root = Path(row["root"])
                    item["inputs"] = {
                        "ui": bool(approved_ui_version(row)),
                        "art": has_files(root / "03_assets"),
                        "motion": has_files(root / "04_motion"),
                        "audio": has_files(root / "05_audio"),
                    }
                    item["prdVersion"] = latest_prd_version(row)
                    item["prdApprovedVersion"] = current_prd_version(row)
                    item["prdVersions"] = prd_versions(row)
                    item["projectInfo"] = project_profile(row)
                    item["developmentMode"] = development_build_mode(row)
                    item["grayboxApproved"] = any(
                        path.is_file() for path in (root / "10_runs" / "development").glob("build-*/graybox-approval.json")
                    )
                    level_version = current_prd_version(row) or latest_prd_version(row)
                    level_document = root / "01_product" / "levels" / str(level_version) / "LEVEL-DESIGN.md"
                    item["levelVersion"] = level_version if level_document.is_file() else None
                    item["levelPlan"] = level_document.read_text(encoding="utf-8") if level_document.is_file() else None
                    item["levelFiles"] = [name for name in ("LEVEL-DESIGN.md", "level-plan.json", "level-change-plan.json")
                                          if level_version and (root / "01_product" / "levels" / str(level_version) / name).is_file()]
                    item["conversations"] = conversations(row)
                    summary_path = root / "09_marketing" / f"build-{row['attempt']:03d}" / "PROJECT-SUMMARY.md"
                    item["projectSummary"] = summary_path.read_text(encoding="utf-8") if summary_path.is_file() else None
                    item["uiVersion"] = current_ui_version(row)
                    item["uiApprovedVersion"] = approved_ui_version(row)
                    item["uiCanResumePages"] = resumable_ui_pages(row)
                    item["uiCanResumeReference"] = bool(resumable_ui_reference_version(row, item["history"]))
                    ui_version = current_ui_version(row)
                    item["uiPreview"] = f"/ui/{row['id']}/{ui_version}/ui-preview.png" if ui_version else None
                    reference_image = next((path for path in (
                        root / "02_ui" / str(ui_version) / "screens"
                    ).glob("ui-reference.*") if path.is_file() and path.suffix.lower() in UI_IMAGE_SUFFIXES), None) if ui_version else None
                    item["uiReference"] = (
                        f"/ui/{row['id']}/{ui_version}/screens/{quote(reference_image.name)}"
                        if reference_image else item["uiPreview"]
                    )
                    item["uiFiles"] = [name for name in ("reference-brief.md", "page-map.md", "asset-plan.md", "required-assets.json", "handoff.md", "ui-page-review.json", "reference-assignment.json", "reference-main-review.json", "pages-assignment.json", "main-review.json")
                                       if ui_version and (root / "02_ui" / ui_version / name).is_file()]
                    screen_payloads = {}
                    if ui_version:
                        published_screens = root / "02_ui" / str(ui_version) / "screens"
                        for path in published_screens.glob("*"):
                            if path.is_file() and path.suffix.lower() in UI_IMAGE_SUFFIXES:
                                screen_payloads[path.stem] = {
                                    "name": path.stem,
                                    "url": f"/ui/{row['id']}/{ui_version}/screens/{quote(path.name)}?v={path.stat().st_mtime_ns}",
                                    "progress": False,
                                }
                        if row["status"] in ("ui_pages_design", "main_review_ui") or resumable_ui_pages(row):
                            progress_screens = root / "10_runs" / "ui" / str(ui_version) / "pages-workspace" / "screens"
                            for name in ("start.png", "level-select.png", "gameplay.png", "result-win.png", "result-lose.png"):
                                path = progress_screens / name
                                if (path.is_file() and path.suffix.lower() in UI_IMAGE_SUFFIXES
                                        and path.stem not in screen_payloads):
                                    screen_payloads[path.stem] = {
                                        "name": path.stem,
                                        "url": f"/ui-progress/{row['id']}/{ui_version}/screens/{quote(path.name)}?v={path.stat().st_mtime_ns}",
                                        "progress": True,
                                    }
                    screen_order = {name: index for index, name in enumerate(
                        ("ui-reference", "ui-preview", "start", "level-select", "gameplay", "result-win", "result-lose"))}
                    item["uiScreens"] = sorted(
                        screen_payloads.values(),
                        key=lambda screen: (screen_order.get(screen["name"], 99), screen["name"]),
                    )
                    production_version = approved_ui_version(row)
                    production_run = production_run_path(row, production_version) if production_version else None
                    item["productionVersion"] = production_version
                    item["productionApprovedVersion"] = approved_production_version(row)
                    item["assetRevisions"] = asset_revisions(row, production_version) if production_version else []
                    item["productionSummary"] = read_json(production_run / "production-summary.json") if production_run else None
                    asset_qa_root = root / "03_assets" / str(production_version) / "qa"
                    asset_qa_report = read_json(asset_qa_root / "ui-asset-qa.json") if production_version else None
                    item["uiAssetQa"] = None
                    if isinstance(asset_qa_report, dict):
                        item["uiAssetQa"] = dict(asset_qa_report)
                        item["uiAssetQa"]["previews"] = [{
                            "page": name,
                            "url": f"/production-qa/{row['id']}/{production_version}/{quote(name)}?v={path.stat().st_mtime_ns}",
                        } for name in UI_ASSET_QA_PAGES
                          for path in (asset_qa_root / "assembly" / name,)
                          if path.is_file()]
                    auto_repair_state = read_json(
                        production_run / "ui-asset-qa-auto-repair.json"
                    ) if production_run else None
                    auto_repair_attempts = int(
                        (auto_repair_state or {}).get("attempts", 0) or 0
                    )
                    item["uiAssetQaRepair"] = {
                        "attempts": auto_repair_attempts,
                        "maxAttempts": UI_ASSET_QA_AUTO_REPAIR_MAX_ATTEMPTS,
                        "maxTargets": UI_ASSET_QA_AUTO_REPAIR_MAX_TARGETS,
                        "exhausted": (
                            auto_repair_attempts >= UI_ASSET_QA_AUTO_REPAIR_MAX_ATTEMPTS
                        ),
                        "lastTargetCount": int(
                            (auto_repair_state or {}).get("targetCount", 0) or 0
                        ),
                        "passed": bool((auto_repair_state or {}).get("passed")),
                        "blockReason": ui_asset_qa_auto_repair_block_reason(
                            asset_qa_report, auto_repair_state,
                        ),
                    }
                    overview_path = root / "03_assets" / str(production_version) / "showcase" / "asset-overview.png"
                    overview_meta = read_json(overview_path.with_suffix(".json")) if production_version else None
                    item["assetOverview"] = ({
                        "url": f"/production-showcase/{row['id']}/{production_version}/asset-overview.png?v={overview_path.stat().st_mtime_ns}",
                        "bytes": overview_path.stat().st_size,
                        "assetCount": (overview_meta or {}).get("assetCount", 0),
                        "width": (overview_meta or {}).get("width"),
                        "height": (overview_meta or {}).get("height"),
                    } if production_version and overview_path.is_file() else None)
                    nine_slice_preview = root / "03_assets" / str(production_version) / "showcase" / "nine-slice-preview.png"
                    item["nineSlicePreview"] = ({
                        "url": f"/production-showcase/{row['id']}/{production_version}/nine-slice-preview.png?v={nine_slice_preview.stat().st_mtime_ns}",
                        "bytes": nine_slice_preview.stat().st_size,
                    } if production_version and nine_slice_preview.is_file() else None)
                    audio_root = root / "05_audio" / str(production_version)
                    audio_events = read_json(audio_root / "audio-events.json") if production_version else None
                    item["productionAudio"] = []
                    for event in ((audio_events or {}).get("events", []) if isinstance(audio_events, dict) else []):
                        if not isinstance(event, dict):
                            continue
                        source_value = str(event.get("source", ""))
                        source = (audio_root / source_value).resolve() if source_value and source_value != "missing" else None
                        available = bool(source and source.is_relative_to(audio_root.resolve()) and source.is_file()
                                         and source.suffix.lower() in AUDIO_SUFFIXES)
                        item["productionAudio"].append({
                            "id": str(event.get("id", "event")),
                            "trigger": str(event.get("trigger", "")),
                            "volume": event.get("volume"),
                            "cooldownMs": event.get("cooldownMs"),
                            "loop": bool(event.get("loop", False)),
                            "generatedPreview": bool(event.get("generatedPreview", False)),
                            "license": str(event.get("license", "")),
                            "baseTrack": str(event.get("baseTrack", "")),
                            "adaptationReason": str(event.get("adaptationReason", "")),
                            "transform": event.get("transform") if isinstance(event.get("transform"), dict) else {},
                            "sourceAuthor": str(event.get("sourceAuthor", "")),
                            "sourceUrl": str(event.get("sourceUrl", "")),
                            "available": available,
                            "duration": audio_clip_duration(source) if available else None,
                            "url": (f"/production-audio/{row['id']}/{production_version}/{quote(source_value)}"
                                    if available else None),
                        })
                    item["productionActivity"] = production_activity(row, item["history"])
                    item["productionRenderContract"] = production_render_contract_status(
                        row, production_version,
                    )
                    item["productionFiles"] = [name for name, path in (
                        ("nine-slice-analysis.json", root / "03_assets" / str(production_version) / "production" / "nine-slice-analysis.json"),
                        ("required-assets.json", root / "03_assets" / str(production_version) / "production" / "required-assets.json"),
                        ("art-report.md", root / "03_assets" / str(production_version) / "production" / "art-report.md"),
                        ("ui-asset-qa.json", root / "03_assets" / str(production_version) / "qa" / "ui-asset-qa.json"),
                        ("motion-report.md", root / "04_motion" / str(production_version) / "motion-report.md"),
                        ("motion-spec.json", root / "04_motion" / str(production_version) / "motion-spec.json"),
                        ("audio-report.md", root / "05_audio" / str(production_version) / "audio-report.md"),
                        ("audio-events.json", root / "05_audio" / str(production_version) / "audio-events.json"),
                        ("audio-library-selection.json", root / "05_audio" / str(production_version) / "audio-library-selection.json"),
                        ("production-summary.json", production_run / "production-summary.json" if production_run else root / "missing"),
                        ("art.log", production_run / "art.log" if production_run else root / "missing"),
                        ("motion.log", production_run / "motion.log" if production_run else root / "missing"),
                        ("audio.log", production_run / "audio.log" if production_run else root / "missing"),
                        ("art-assignment.json", production_run / "art-assignment.json" if production_run else root / "missing"),
                        ("art-main-review.json", production_run / "art-main-review.json" if production_run else root / "missing"),
                        ("ui-asset-qa-assignment.json", production_run / "ui-asset-qa-assignment.json" if production_run else root / "missing"),
                        ("ui-asset-qa.log", production_run / "ui-asset-qa.log" if production_run else root / "missing"),
                        ("motion-assignment.json", production_run / "motion-assignment.json" if production_run else root / "missing"),
                        ("motion-main-review.json", production_run / "motion-main-review.json" if production_run else root / "missing"),
                        ("audio-assignment.json", production_run / "audio-assignment.json" if production_run else root / "missing"),
                        ("audio-main-review.json", production_run / "audio-main-review.json" if production_run else root / "missing"),
                    ) if production_version and path.is_file()]
                    item["productionAssets"] = []
                    usage_data = read_json(engine / "assets" / "game" / "art" / "art-usage.json") or {}
                    usage_entries = usage_data.get("assets") if isinstance(usage_data, dict) else None
                    used_asset_ids = {
                        entry.get("assetId") for entry in (usage_entries or [])
                        if isinstance(entry, dict) and entry.get("status") == "used"
                    }
                    filter_production_assets = should_filter_production_assets(
                        row, production_version, usage_entries,
                    )
                    item["productionAssetFilterApplied"] = filter_production_assets
                    item["unusedProductionAssets"] = sum(
                        1 for entry in (usage_entries or [])
                        if isinstance(entry, dict) and entry.get("status") == "unused"
                    )
                    if production_version:
                        for kind, base in (
                            ("art", root / "03_assets" / production_version / "production"),
                            ("motion", root / "04_motion" / production_version / "frames"),
                        ):
                            if base.is_dir():
                                for path in sorted(base.rglob("*")):
                                    if path.is_file() and path.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
                                        relative = path.relative_to(base).as_posix()
                                        if kind == "art" and filter_production_assets and path.stem not in used_asset_ids:
                                            continue
                                        item["productionAssets"].append({
                                            "kind": kind, "name": path.stem, "file": relative,
                                            "bytes": path.stat().st_size,
                                            "url": f"/production-asset/{row['id']}/{production_version}/{kind}/{quote(relative)}",
                                        })
                    rows.append(item)
            return self.reply(rows)
        if self.path == "/api/environment":
            return self.reply({"settings": read_json(SETTINGS) or {}})
        if self.path == "/api/runtime":
            return self.reply(runtime_payload())
        super().do_GET()

    def do_POST(self):
        allowed = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
        host = self.headers.get("Host")
        if host not in allowed or self.headers.get("Origin", f"http://{host}") != f"http://{host}":
            return self.reply({"error": "请从本地工作台提交。"}, 403)
        if self.headers.get_content_type() != "application/json":
            return self.reply({"error": "请求必须是 JSON。"}, 415)
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 65536:
                raise ValueError("提交内容为空或过长。")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError("请检查表单内容。")
            if self.path == "/api/marketing/profile":
                with closing(connect()) as db, db:
                    return self.reply(save_marketing_profile(db, body))
            if self.path == "/api/marketing/agent":
                with closing(connect()) as db, db:
                    return self.reply(save_marketing_agent(db, body))
            if self.path == "/api/marketing/skill":
                with closing(connect()) as db, db:
                    return self.reply(save_marketing_skill(db, body))
            if self.path == "/api/marketing/task":
                with closing(connect()) as db, db:
                    task_id = create_marketing_task(db, body)
                return self.reply({"ok": True, "task_id": task_id}, 201)
            if self.path == "/api/marketing/run":
                artifact_id = run_marketing_agent(str(body.get("task_id", "")), str(body.get("step", "")))
                return self.reply({"ok": True, "artifact_id": artifact_id})
            if self.path == "/api/marketing/review":
                with closing(connect()) as db, db:
                    review_marketing_task(db, body)
                return self.reply({"ok": True})
            if any(not isinstance(value, str) for value in body.values()):
                raise ValueError("请检查表单内容。")
            if self.path == "/api/proposal":
                return self.reply(self.generate_proposal(body))
            if self.path == "/api/pick":
                return self.reply({"path": pick_local_path(body.get("kind", ""), body.get("current", ""))})
            if self.path == "/api/environment":
                report = environment_report(body)
                if report["ok"]:
                    saved = {key: str(clean_path(body.get(key, ""))) for key in ("root", "project", "cocos")}
                    saved["git"] = body.get("git", "").strip()
                    saved["audioLibrary"] = body.get("audioLibrary", "").strip()
                    saved["gameDesignLibrary"] = body.get("gameDesignLibrary", "").strip()
                    ensure_games_repository(saved["root"], saved["git"])
                    write_json(SETTINGS, saved)
                    report["settings"] = saved
                return self.reply(report)
            if self.path == "/api/chat" and body.get("scope") == "product":
                return self.reply(self.record_product_chat(body))
            if self.path == "/api/cancel":
                job_id = body.get("id", "")
                if not re.fullmatch(r"[0-9a-f]{32}", job_id):
                    raise ValueError("任务标识无效，请刷新后重试。")
                if not request_active_task_stop(job_id):
                    raise ValueError("当前没有正在生成的对话任务。")
                set_main_agent_runtime("failed", "任务已手动停止", "本轮生成已中断，旧版本保持不变。")
                return self.reply({"ok": True, "stopped": True})
            action_result = None
            with closing(connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                if self.path == "/api/jobs":
                    self.create_job(db, body)
                elif self.path == "/api/open":
                    self.open_item(db, body)
                elif self.path == "/api/action":
                    action_result = self.apply_action(db, body)
                elif self.path == "/api/chat":
                    self.record_chat(db, body)
                else:
                    return self.reply({"error": "路径不存在。"}, 404)
        except (ValueError, KeyError, OSError, RuntimeError, subprocess.TimeoutExpired) as error:
            if self.path == "/api/proposal":
                with RUNTIME_LOCK:
                    planning = MAIN_AGENT_RUNTIME.get("state") == "planning"
                    started_at = MAIN_AGENT_RUNTIME.get("startedAt")
                if planning:
                    set_main_agent_runtime(
                        "failed", "主 Agent 策划失败", str(error), started_at=started_at,
                    )
            return self.reply({"error": str(error)}, 400)
        self.reply({"ok": True, **(action_result or {})})

    def generate_proposal(self, body):
        codex = codex_executable()
        if not codex:
            raise ValueError("请安装并登录 Codex CLI，确认它在 PATH 中。")
        started_at = time.time()
        direction = body.get("direction", "")[:500]
        set_main_agent_runtime(
            "planning", "主 Agent 正在策划",
            "正在分析题材、核心循环、地图场景、页面和验收条件。", started_at=started_at,
        )
        idea_dir = DATA / "proposals" / uuid.uuid4().hex
        idea_dir.mkdir(parents=True)
        result_file = idea_dir / "result.json"
        schema_file = idea_dir / "proposal-schema.json"
        write_json(schema_file, {
            "type": "object",
            "properties": {"brief": {"type": "string"}},
            "required": ["brief"],
            "additionalProperties": False,
        })
        prompt = ("你是休闲小游戏制作人。根据下面的方向，生成可用 Cocos Creator 实现的单场景 2D 小游戏 PRD。"
                  "用简洁中文 Markdown 写明核心循环、操作、页面、音画反馈、首版边界和可复现的验收条件。"
                  "不要创建或修改任何文件，不要返回文件路径、链接或完成说明。"
                  "请在结构化结果的 brief 字段中直接返回完整 Markdown 正文，供用户在工作台内阅读和审批。\n方向：" + direction)
        prompt, planner_timeout, agent_config = studio_agent_execution("product-planner", prompt, idea_dir, 180)
        (idea_dir / "prompt.md").write_text(prompt, encoding="utf-8")
        run_command(["git", "init", "-q"], idea_dir, idea_dir / "codex.log", 20)
        try:
            run_command(studio_agent_args([codex, "-a", "never", "exec", "--sandbox", "read-only", "--json",
                         "--output-schema", schema_file.name, "-o", result_file.name, "-"],
                        agent_config), idea_dir, idea_dir / "codex.log", planner_timeout, prompt=prompt.encode("utf-8"))
        except subprocess.TimeoutExpired as error:
            log_text = (idea_dir / "codex.log").read_text(encoding="utf-8", errors="replace")
            if "UnknownIssuer" in log_text or "failed to connect" in log_text:
                message = "主 Agent 无法连接 Codex 服务，请检查本机网络、代理或 HTTPS 证书后重试。"
                set_main_agent_runtime("failed", "主 Agent 策划失败", message, started_at=started_at)
                raise ValueError(message) from error
            message = "主 Agent 策划超过 3 分钟仍未完成，请检查 Codex 日志后重试。"
            set_main_agent_runtime("failed", "主 Agent 策划超时", message, started_at=started_at)
            raise ValueError(message) from error
        try:
            brief = json.loads(result_file.read_text(encoding="utf-8"))["brief"].strip()
        except (OSError, json.JSONDecodeError, KeyError, TypeError) as error:
            set_main_agent_runtime("failed", "主 Agent 产出无效", "没有收到结构化的完整 PRD，请重试。", started_at=started_at)
            raise ValueError("主 Agent 没有返回结构化的完整 PRD。") from error
        path_only = bool(re.fullmatch(r"\s*\[[^\]]+\]\([^\)]+\)\s*", brief))
        if len(brief) < 500 or not re.search(r"^#\s+\S+", brief, re.MULTILINE) or path_only:
            message = "主 Agent 返回的 PRD 正文不完整，已阻止提交，请重新生成。"
            set_main_agent_runtime("failed", "主 Agent 产出不完整", message, started_at=started_at)
            raise ValueError(message)
        (idea_dir / "PRD.md").write_text(brief, encoding="utf-8")
        set_main_agent_runtime(
            "completed", "主 Agent 策划完成",
            "玩法 PRD 已生成，正在等待你确认后创建项目。", started_at=started_at,
        )
        return {"brief": brief}

    def open_item(self, db, body):
        row = db.execute("SELECT * FROM jobs WHERE id=?", (body["id"],)).fetchone()
        if not row:
            raise ValueError("项目不存在。")
        if body["kind"] == "play":
            attempt = int(body.get("attempt", row["attempt"]))
            if not 1 <= attempt <= row["attempt"]:
                raise ValueError("构建版本不存在。")
            version_row = {**dict(row), "attempt": attempt}
            if not (folders(version_row)[2] / "game" / "index.html").is_file():
                raise ValueError("构建尚未就绪。")
            webbrowser.open(f"http://127.0.0.1:{PLAY_PORT}/play/{row['id']}/{attempt}/index.html")
        elif body["kind"] == "folder" and os.name == "nt":
            os.startfile(row["root"])
        else:
            raise ValueError("当前环境无法打开。")

    def create_job(self, db, body):
        title = body.get("title", "").strip()
        project = clean_path(body["project"])
        cocos = clean_path(body["cocos"])
        engine = body.get("engine", "cocos-creator").strip()
        device = body.get("device", "mobile").strip()
        orientation = body.get("orientation", "portrait").strip()
        production_mode = body.get("production_mode", "standard").strip()
        if not title:
            raise ValueError("请填写项目名称。")
        if engine not in ("cocos-creator",):
            raise ValueError("当前版本仅支持 Cocos Creator 游戏引擎。")
        if device not in ("pc", "mobile"):
            raise ValueError("请选择 PC 或手机运行设备。")
        if orientation not in ("landscape", "portrait"):
            raise ValueError("请选择横屏或竖屏方向。")
        if production_mode not in ("standard", "prototype"):
            raise ValueError("请选择完整制作或快速原型模式。")
        report = environment_report(body)
        if not report["ok"]:
            problems = [item["detail"] for item in report["checks"] if not item["ok"]]
            raise ValueError("环境检查未通过：" + " ".join(problems))
        job = uuid.uuid4().hex
        parent = clean_path(body.get("root", ""))
        root = parent.resolve() / ("game-" + job[:12])
        root.mkdir(parents=True)
        for name in ("01_product/prd", "02_ui", "03_assets", "04_motion", "05_audio",
                     "06_cocos", "07_builds", "08_qa", "09_marketing", "10_runs"):
            (root / name).mkdir(parents=True)
        write_json(root / "project-profile.json", {
            "schema": 1, "name": title, "engine": engine,
            "engineLabel": "Cocos Creator", "device": device,
            "deviceLabel": "PC" if device == "pc" else "手机",
            "orientation": orientation,
            "orientationLabel": "横屏" if orientation == "landscape" else "竖屏",
            "productionMode": production_mode,
            "productionModeLabel": "快速原型" if production_mode == "prototype" else "完整制作",
            "createdAt": now_iso(),
        })
        initial_status = "product_draft"
        note = "项目已创建。请与主 Agent 沟通玩法，或导入外部 PRD。"
        db.execute("INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (job, title, "", str(project.resolve()), str(cocos.resolve()), "",
                    initial_status, note, 1, "", 0, str(root)))
        save_project(db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone())
        db.execute("INSERT INTO events VALUES (?,?,?,?)", (job, time.time(), initial_status, note))
        refresh_project_archive(db, job)

    def apply_action(self, db, body):
        row = db.execute("SELECT * FROM jobs WHERE id=?", (body["id"],)).fetchone()
        if not row or str(row["attempt"]) != body.get("attempt"):
            raise ValueError("项目版本已更新，请刷新。")
        action = body["action"]
        project_completed = False
        if action in ("preview_package_cleanup", "cleanup_packages"):
            paths = historical_package_paths(row)
            plan = hashlib.sha256("\0".join(paths).encode("utf-8")).hexdigest()
            if action == "preview_package_cleanup":
                return {"paths": paths, "plan": plan}
            if body.get("plan") != plan:
                raise ValueError("可清理的构建包已变化，请重新预览后再确认。")
            root = Path(row["root"]).resolve()
            removed, skipped = [], []
            for relative in paths:
                target = root / relative
                if target.resolve() != target or root not in target.parents:
                    skipped.append(relative)
                    continue
                try:
                    shutil.rmtree(target)
                except OSError:
                    skipped.append(relative)
                else:
                    removed.append(relative)
            if removed:
                note = f"已清理 {len(removed)} 个旧构建包或浏览器缓存，保留版本记录和固定工程。"
                db.execute("INSERT INTO events VALUES (?,?,?,?)", (row["id"], time.time(), "cleanup", note))
                refresh_project_archive(db, row["id"])
            return {"removed": removed, "skipped": skipped}
        if action == "delete_attempt":
            try:
                number = int(body.get("deleteAttempt", ""))
            except ValueError as error:
                raise ValueError("请选择有效的历史构建。") from error
            deletion = delete_failed_attempt(row, number)
            freed_mb = deletion["bytes"] / (1024 * 1024)
            note = f"已删除失败的 build-{number:03d}，释放约 {freed_mb:.1f} MB。"
            db.execute("INSERT INTO events VALUES (?,?,?,?)", (row["id"], time.time(), "cleanup", note))
            refresh_project_archive(db, row["id"])
        elif action == "stop_task":
            if row["status"] not in STOPPABLE_TASK_STATUSES:
                raise ValueError("当前没有可停止的排队或执行中任务。")
            stopped_stage = row["status"]
            note = "任务已由你手动停止。已生成的文件、版本记录和日志均已保留，可修改要求后重新提交。"
            failure = {
                "schema": 1,
                "job_id": row["id"],
                "build": f"build-{row['attempt']:03d}",
                "failed_at": now_iso(),
                "stage": stopped_stage,
                "role": STAGE_ROLES.get(stopped_stage, "主 Agent"),
                "type": "TaskCancelled",
                "message": note,
                "retryable": True,
                "fix_action": "检查并修改本轮要求后，在当前阶段重新提交任务。",
            }
            if stopped_stage in ("ui_queued", "ui_design", "ui_pages_queued", "ui_pages_design", "main_review_ui"):
                ui_runs = sorted((Path(row["root"]) / "10_runs" / "ui").glob("v*.*"))
                failure_run = ui_runs[-1] if ui_runs else Path(row["root"]) / "10_runs" / "ui" / "unknown"
                write_json(failure_run / "failure.json", failure)
            elif stopped_stage in ("production_queued", "art_design", "asset_qa", "main_review_art", "motion_design", "main_review_motion", "audio_design", "main_review_audio", "asset_repair_queued", "asset_repair"):
                ui_version = approved_ui_version(row) or current_ui_version(row) or "unknown"
                write_json(production_run_path(row, ui_version) / "failure.json", failure)
            else:
                write_json(folders(row)[0] / "failure.json", failure)
                record_run(row, stopped_stage, note, "failed", failure=failure)
            status = "blocked"
            db.execute("UPDATE jobs SET status=?,note=? WHERE id=?", (status, note, row["id"]))
            request_task_stop(row["id"])
        elif action == "revise_prd":
            if row["status"] in PRD_BUSY_STATUSES:
                raise ValueError("当前任务正在执行，请等待进入确认或待处理状态后再调整 PRD。")
            brief = body.get("brief", "").strip()
            summary = body.get("feedback", "").strip()
            if not brief or len(brief) > PRD_MAX_CHARS or not re.search(r"^#\s+\S+", brief, re.MULTILINE):
                raise ValueError(f"PRD 必须包含 Markdown 一级标题，且不能超过 {PRD_MAX_CHARS} 字符。")
            if not summary:
                raise ValueError("请填写本次 PRD 调整说明。")
            root = Path(row["root"])
            prd_version = next_prd_version(row)
            prd_folder = root / "01_product" / "prd" / prd_version
            prd_folder.mkdir(parents=True)
            prd = prd_folder / "PRD.md"
            prd.write_text(brief, encoding="utf-8")
            product_phase = row["status"] in ("product_draft", "product_review")
            write_json(prd_folder / "approval.json", {
                "schema": 1, "type": "gameplay_prd", "version": prd_version,
                "status": "draft" if product_phase else "approved",
                "approved_by": None if product_phase else "用户",
                "approved_at": None if product_phase else now_iso(),
                "change_summary": summary,
                "prd_sha256": file_record(root, prd, "prd")["sha256"],
            })
            if product_phase:
                status = "product_review"
                note = f"{prd_version} PRD 草稿已生成；可继续沟通修改，确认后进入关卡策划。"
            else:
                status = "level_queued"
                note = f"{prd_version} 产品 PRD 已确认；主 Agent 正在按新玩法重新派发关卡策划。"
            feedback = (row["feedback"] + f"\nPRD {prd_version} 调整：{summary}").strip()
            db.execute("UPDATE jobs SET brief=?,status=?,note=?,feedback=?,auto_retries=0 WHERE id=?",
                       (brief, status, note, feedback, row["id"]))
            save_project(db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone())
        elif action == "import_prd" and row["status"] in ("product_draft", "product_review"):
            source = clean_path(body.get("path", ""))
            if (not source.is_absolute() or not source.is_file()
                    or source.suffix.lower() not in (".md", ".txt")):
                raise ValueError("请选择有效的 Markdown 或 TXT 格式 PRD。")
            if source.stat().st_size > 1024 * 1024:
                raise ValueError("PRD 文件不能超过 1 MB。")
            try:
                brief = source.read_text(encoding="utf-8-sig").strip()
            except UnicodeDecodeError as error:
                raise ValueError("PRD 文件必须使用 UTF-8 编码。") from error
            if len(brief) > PRD_MAX_CHARS:
                overflow = len(brief) - PRD_MAX_CHARS
                raise ValueError(
                    f"PRD 共 {len(brief)} 个字符，超过 {PRD_MAX_CHARS} 字符限制；"
                    f"请精简 {overflow} 个字符后重新导入。"
                )
            if not re.search(r"^#\s+\S+", brief, re.MULTILINE):
                raise ValueError("外部 PRD 缺少 Markdown 一级标题，请在标题行开头使用“# 标题”。")
            Handler.apply_action(self, db, {
                "id": row["id"], "attempt": str(row["attempt"]), "action": "revise_prd",
                "brief": brief, "feedback": f"从外部导入 {source.name}",
            })
            imported_version = latest_prd_version(row)
            archive = Path(row["root"]) / "01_product" / "imports"
            archive.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, archive / f"{imported_version}-{source.name}")
            refresh_project_archive(db, row["id"])
            return
        elif action == "confirm_prd" and row["status"] == "product_review":
            version = latest_prd_version(row)
            if not version:
                raise ValueError("当前还没有可确认的 PRD。")
            approval_path = Path(row["root"]) / "01_product" / "prd" / version / "approval.json"
            approval = read_json(approval_path) or {}
            approval.update({
                "status": "approved", "approved_by": "用户", "approved_at": now_iso(),
            })
            write_json(approval_path, approval)
            status = "level_queued"
            note = f"{version} 产品 PRD 已确认；正在派发关卡策划 Agent。"
            db.execute("UPDATE jobs SET status=?,note=?,auto_retries=0 WHERE id=?",
                       (status, note, row["id"]))
            save_project(db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone())
        elif action == "resume_ui_reference" and row["status"] == "blocked":
            history = db.execute("SELECT status FROM events WHERE job=? ORDER BY rowid", (row["id"],)).fetchall()
            version = resumable_ui_reference_version(row, history)
            if version is None:
                raise ValueError("未找到与当前 PRD 匹配且完成交付的 UI 参考图。")
            publish_ui_reference(db, row, version)
            return
        elif action == "resume_ui_pages" and row["status"] == "blocked":
            if not resumable_ui_pages(row):
                raise ValueError("没有找到可继续使用的完整 UI 页面，请重新生成参考图。")
            version = current_ui_version(row)
            run = ui_run_path(row, version)
            write_json(run / "resume.json", {
                "schema": 1, "version": version, "reuseGeneratedPages": True,
                "requestedAt": now_iso(), "reason": "页面已生成，仅继续素材拆解与导出",
            })
            status = "ui_pages_queued"
            note = f"{version} 五张 UI 页面已保留；正在重新排队，只继续素材拆解与导出。"
            db.execute("UPDATE jobs SET status=?,note=?,auto_retries=0 WHERE id=?",
                       (status, note, row["id"]))
        elif action in ("approve_graybox", "convert_prototype") and row["status"] == "review":
            if development_build_mode(row) != "graybox":
                raise ValueError("当前构建不是灰盒验证版本。")
            require_gameplay_regression(row)
            converting = action == "convert_prototype"
            project_mode = project_production_mode(row)
            if not converting and project_mode != "standard":
                raise ValueError("快速原型项目可直接进行最终验收，无需进入完整 UI 制作。")
            run, workspace, output, _ = folders(row)
            build = f"build-{row['attempt']:03d}"
            if converting:
                if project_mode != "prototype":
                    raise ValueError("当前项目已经是完整制作模式。")
                if not ((workspace / "assets").is_dir() and (workspace / "settings").is_dir()
                        and (output / "game" / "index.html").is_file()):
                    raise ValueError("当前灰盒缺少可复用的 Cocos 工程或试玩包，无法转完整制作。")
                if not development_mode_path(row).is_file():
                    write_development_mode(row, "graybox")
            write_json(run / "graybox-approval.json", {
                "schema": 1,
                "build": build,
                "status": "approved",
                "approvedBy": "用户",
                "approvedAt": now_iso(),
                "nextStage": "ui_queued",
            })
            version = current_prd_version(row)
            ui_version = next_ui_version(Path(row["root"]))
            direction = f"灰盒 {build} 已通过；依据产品 PRD {version} 和灰盒验证结果设计正式 UI。"
            status, note = "ui_queued", f"灰盒 {build} 已通过；正在派发首张正式 UI 参考图设计。"
            if converting:
                direction += "沿用灰盒已经验证的玩法、关卡和操作流程，按正式视觉设计页面和素材。"
                profile = project_profile(row)
                profile.update({
                    "productionMode": "standard", "productionModeLabel": "完整制作",
                    "formalProductionBase": build,
                })
                note = f"已切换到完整制作，沿用灰盒 {build} 和现有 Cocos 工程；正在派发正式 UI 参考图。"
            save_ui_task_request(row, ui_version, direction, "none")
            if converting:
                write_json(Path(row["root"]) / "project-profile.json", profile)
            db.execute("UPDATE jobs SET status=?,note=?,auto_retries=0 WHERE id=?",
                       (status, note, row["id"]))
        elif action == "start_ui" and row["status"] in ("blocked", "review"):
            direction = body.get("feedback", "").strip()
            if row["status"] == "review" and development_build_mode(row) == "graybox":
                require_gameplay_regression(row)
                write_json(folders(row)[0] / "graybox-approval.json", {
                    "schema": 1,
                    "build": f"build-{row['attempt']:03d}",
                    "status": "approved",
                    "approvedBy": "用户",
                    "approvedAt": now_iso(),
                    "nextStage": "ui_queued",
                })
            existing_version = approved_ui_version(row)
            target_version = next_ui_version(Path(row["root"]))
            if existing_version:
                if not direction:
                    raise ValueError("请填写需要调整的 UI 内容。")
                status, note = "ui_queued", f"已安排 UI 设计 Agent 基于 {existing_version} 调整现有 UI，原版本继续保留。"
                request = direction
            else:
                status, note = "ui_queued", "已安排 UI 设计 Agent 生成首张 UI 参考图。"
                request = direction or "依据已确认 PRD 完成首版 UI。"
            staged_reference = stage_ui_reference(row, body.get("reference", ""), target_version)
            save_ui_task_request(row, target_version, direction, body.get("referenceMode", "element"))
            if staged_reference:
                request += f"\n本轮附加参考图：{staged_reference.relative_to(Path(row['root'])).as_posix()}"
                note += " 已附带用户参考图。"
            feedback = (row["feedback"] + "\nUI 设计要求：" + request).strip()
            db.execute("UPDATE jobs SET status=?,note=?,feedback=? WHERE id=?",
                       (status, note, feedback, row["id"]))
        elif action == "approve_ui" and row["status"] == "ui_review":
            design = Path(row["design"])
            ui_version = current_ui_version(row)
            if not ui_version or not design.is_file():
                raise ValueError("当前 UI 版本或预览图不存在。")
            ui_folder = Path(row["root"]) / "02_ui" / ui_version
            write_json(ui_folder / "approval.json", {
                "schema": 1, "type": "ui_design", "version": ui_version,
                "status": "approved", "approved_by": "用户", "approved_at": now_iso(),
                "image_sha256": file_record(Path(row["root"]), design, "approved_ui")["sha256"],
            })
            extracted = ui_folder / "assets"
            if extracted.is_dir():
                shutil.copytree(extracted, Path(row["root"]) / "03_assets" / ui_version / "ui", dirs_exist_ok=True)
            status, note = "production_queued", f"{ui_version} UI 方案已通过，正在派发美术、动画和音效制作。"
            feedback = (row["feedback"] + f"\n严格使用已批准的 {ui_version} UI；先完成美术与动画交付，再进入开发。").strip()
            db.execute("UPDATE jobs SET status=?,note=?,feedback=?,auto_retries=0 WHERE id=?",
                       (status, note, feedback, row["id"]))
            save_project(db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone())
        elif action == "retry_ui" and (
                row["status"] == "ui_review"
                or (row["status"] == "blocked" and current_ui_version(row))):
            feedback = body.get("feedback", "").strip()
            if not feedback:
                raise ValueError("请填写 UI 修改意见。")
            version = current_ui_version(row)
            if not version:
                raise ValueError("当前 UI 版本不存在。")
            staged_reference = stage_ui_reference(row, body.get("reference", ""), version)
            save_ui_task_request(row, version, feedback, body.get("referenceMode", "element"))
            status, note = "ui_pages_queued", "完整 UI 页面已退回；将沿用已确认的参考图重新设计页面和素材。"
            if staged_reference:
                feedback += f"\n本轮附加参考图：{staged_reference.relative_to(Path(row['root'])).as_posix()}"
                note += " 已附带用户参考图。"
            db.execute("UPDATE jobs SET status=?,note=?,feedback=? WHERE id=?",
                       (status, note, (row["feedback"] + "\nUI 返工：" + feedback).strip(), row["id"]))
        elif action == "approve_ui_reference" and row["status"] == "ui_reference_review":
            version = current_ui_version(row)
            if not version or not Path(row["design"]).is_file():
                raise ValueError("当前 UI 参考图不存在。")
            status, note = "ui_pages_queued", f"{version} UI 参考图已确认，正在派发其他页面设计。"
            feedback = (row["feedback"] + f"\n用户已确认 {version} 参考图的视觉和地图方向；其他页面必须严格延续。").strip()
            db.execute("UPDATE jobs SET status=?,note=?,feedback=? WHERE id=?",
                       (status, note, feedback, row["id"]))
        elif action == "retry_ui_reference" and row["status"] == "ui_reference_review":
            feedback = body.get("feedback", "").strip()
            if not feedback:
                raise ValueError("请填写参考图修改意见。")
            version = next_ui_version(Path(row["root"]))
            staged_reference = stage_ui_reference(row, body.get("reference", ""), version)
            save_ui_task_request(row, version, feedback, body.get("referenceMode", "element"))
            status, note = "ui_queued", "UI 参考图已退回，将根据意见生成新的参考版本。"
            if staged_reference:
                feedback += f"\n本轮附加参考图：{staged_reference.relative_to(Path(row['root'])).as_posix()}"
                note += " 已附带用户参考图。"
            db.execute("UPDATE jobs SET status=?,note=?,feedback=? WHERE id=?",
                       (status, note, (row["feedback"] + "\n参考图返工：" + feedback).strip(), row["id"]))
        elif action == "set_ui":
            design = clean_path(body.get("design", ""))
            if not design.is_absolute() or not design.is_file() or design.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
                raise ValueError("请选择有效的 UI 定稿图片。")
            target_name = str(body.get("target", "reference")).strip() or "reference"
            root = Path(row["root"])
            if target_name in UI_SCREEN_TARGETS:
                if row["status"] not in ("ui_review", "review", "blocked"):
                    raise ValueError("当前 UI 仍在制作或验收中，请等待进入 UI 确认阶段后再导入对应页面。")
                if design.suffix.lower() != ".png":
                    raise ValueError("导入单个 UI 页面必须使用 PNG 图片。")
                base_version = current_ui_version(row)
                base_folder = root / "02_ui" / str(base_version) if base_version else None
                base_screen = base_folder / "screens" / f"{target_name}.png" if base_folder else None
                if not base_version or not base_folder.is_dir() or not base_screen.is_file():
                    raise ValueError("当前 UI 版本缺少对应页面，无法进行页面级替换。")
                expected_size = png_dimensions(base_screen)
                actual_size = png_dimensions(design)
                if not actual_size:
                    raise ValueError("无法读取 PNG 页面尺寸，请重新导出有效图片。")
                if expected_size:
                    expected_ratio = expected_size[0] / expected_size[1]
                    actual_ratio = actual_size[0] / actual_size[1]
                    ratio_delta = abs(actual_ratio - expected_ratio) / expected_ratio
                    if ratio_delta > 0.03:
                        raise ValueError(
                            f"页面宽高比需要接近 {expected_size[0]}:{expected_size[1]}，"
                            f"实际尺寸为 {actual_size[0]}×{actual_size[1]}；请按相同竖屏比例导出。"
                        )
                    if actual_size[0] < expected_size[0] or actual_size[1] < expected_size[1]:
                        raise ValueError(
                            f"页面分辨率不能低于 {expected_size[0]}×{expected_size[1]}，"
                            f"实际为 {actual_size[0]}×{actual_size[1]}。"
                        )
                ui_version = next_ui_version(root)
                ui_folder = root / "02_ui" / ui_version
                shutil.copytree(base_folder, ui_folder)
                for stale in ("approval.json", "main-review.json", "ui-page-review.json"):
                    (ui_folder / stale).unlink(missing_ok=True)
                target = ui_folder / "screens" / f"{target_name}.png"
                shutil.copy2(design, target)
                write_json(ui_folder / "external-import.json", {
                    "schema": 1, "type": "ui_screen_override", "version": ui_version,
                    "baseVersion": base_version, "screen": target_name,
                    "source": str(design), "importedAt": now_iso(),
                    "sourceSize": {"width": actual_size[0], "height": actual_size[1]},
                    "displayBaseline": ({"width": expected_size[0], "height": expected_size[1]}
                                        if expected_size else None),
                    "image_sha256": file_record(root, target, "external_ui_screen")["sha256"],
                })
                gameplay = ui_folder / "screens" / "gameplay.png"
                design_path = gameplay if gameplay.is_file() else target
                note = f"{ui_version} 已导入外部 {target_name} 页面；其他页面沿用 {base_version}，等待你确认完整 UI。"
                feedback = (row["feedback"] +
                            f"\n用户从外部导入 {ui_version} 的 {target_name} 页面，基于 {base_version}，其他页面保持不变。").strip()
                db.execute("UPDATE jobs SET status='ui_review',note=?,feedback=?,auto_retries=0,design=? WHERE id=?",
                           (note, feedback, str(design_path), row["id"]))
                save_project(db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone())
                return
            if target_name != "reference":
                raise ValueError("请选择要导入的 UI 页面。")
            if row["status"] not in ("blocked", "review", "ui_reference_review", "ui_review"):
                raise ValueError("当前 UI 仍在制作或验收中，请等待进入 UI 确认阶段后再更换参考图。")
            ui_version = next_ui_version(root)
            ui_folder = root / "02_ui" / ui_version
            screens = ui_folder / "screens"
            screens.mkdir(parents=True)
            target = screens / ("ui-reference" + design.suffix.lower())
            shutil.copy2(design, target)
            if row["status"] == "review":
                save_review(row, "返工", "用户提供了新的 UI 定稿。", defects=["按新 UI 定稿重新开发"], retest=["核对新 UI 定稿一致性"])
            status, note = "ui_pages_queued", f"{ui_version} UI 参考图已确认，正在派发其他页面设计。"
            feedback = (row["feedback"] + f"\n用户提供并确认 {ui_version} UI 参考图；其他页面必须严格延续其视觉和地图方向。").strip()
            db.execute("UPDATE jobs SET status=?,note=?,feedback=?,auto_retries=0,design=? WHERE id=?",
                       (status, note, feedback, str(target), row["id"]))
            save_project(db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone())
        elif action == "start_production" and row["status"] in ("blocked", "review"):
            version = approved_ui_version(row)
            if not version:
                raise ValueError("当前项目没有已批准的 UI，不能进入素材制作。")
            if approved_production_version(row):
                raise ValueError("当前素材包已经批准，可直接重新安排开发。")
            if row["status"] == "review":
                save_review(row, "返工", "转入素材制作，补齐美术、动画和音效交付。",
                            defects=["补齐美术、动画与音效输入"], retest=["核对素材、动画和音效规格"])
            failure = read_json(production_run_path(row, version) / "failure.json") or {}
            if row["status"] == "blocked" and failure.get("type") == "TaskCancelled":
                status, note = "production_queued", f"已安排继续 {version} 素材制作，使用同一版已批准 UI 和已保存的产物。"
                feedback = row["feedback"]
            else:
                status, note = "production_queued", f"{version} UI 已确认，正在派发美术、动画和音效制作。"
                feedback = (row["feedback"] + f"\n基于已批准的 {version} UI 补齐美术、动画和音效交付。").strip()
            db.execute("UPDATE jobs SET status=?,note=?,feedback=?,auto_retries=0 WHERE id=?",
                       (status, note, feedback, row["id"]))
        elif action == "approve_production" and row["status"] == "production_review":
            version = approved_ui_version(row)
            run = production_run_path(row, version) if version else None
            if not version or not run or not (run / "production-summary.json").is_file():
                status, note = "production_queued", (
                    f"{version} 素材返修已保留，但动画或音效尚未完成；已继续素材生产流程，"
                    "全部交付完成前不会进入开发。"
                )
                db.execute("UPDATE jobs SET status=?,note=?,auto_retries=0 WHERE id=?",
                           (status, note, row["id"]))
            else:
                production = Path(row["root"]) / "03_assets" / version / "production"
                required_manifest = read_json(production / "required-assets.json")
                preliminary_manifest = read_json(
                    Path(row["root"]) / "02_ui" / version / "required-assets.json"
                )
                production_summary = read_json(run / "production-summary.json") or {}
                art_required = bool((production_summary.get("art") or {}).get("required"))
                if not isinstance(required_manifest, dict):
                    if (art_required or any(production.glob("*.png"))
                            or (isinstance(preliminary_manifest, dict)
                                and bool(ui_render_contract_targets(preliminary_manifest)))):
                        raise ValueError("素材批准失败：缺少 required-assets.json，无法执行发布前视觉验收。")
                else:
                    approval_errors = []
                    render_analysis = read_json(production / "nine-slice-analysis.json")
                    approval_errors.extend(render_contract_review_errors(
                        preliminary_manifest, required_manifest, render_analysis, delivery_folder=production,
                    ))
                    approval_errors.extend(missing_required_assets(required_manifest, production))
                    approval_errors.extend(required_asset_file_errors(required_manifest, production))
                    approval_errors.extend(cached_required_asset_visual_errors(required_manifest, production))
                    if approval_errors:
                        raise ValueError("素材批准失败：" + "；".join(approval_errors))
                write_json(run / "approval.json", {
                    "schema": 1, "type": "production_assets", "version": version,
                    "status": "approved", "approved_by": "用户", "approved_at": now_iso(),
                })
                for revision_file in (Path(row["root"]) / "03_assets" / version / "revisions").glob("r*/revision.json"):
                    revision = read_json(revision_file)
                    if isinstance(revision, dict) and revision.get("status") == "pending_approval":
                        revision.update({"status": "approved", "approvedAt": now_iso(), "approvedBy": "用户"})
                        write_json(revision_file, revision)
                previous = folders(row)[1]
                status, note = "queued", f"{version} 美术、动画与音效交付已通过，正在创建新开发构建。"
                feedback = (row["feedback"] + f"\n严格使用已批准的 {version} UI、美术素材和动画规格开发。拒绝自行改版。").strip()
                db.execute("UPDATE jobs SET status=?,note=?,attempt=attempt+1,feedback=?,auto_retries=0,project=? WHERE id=?",
                           (status, note, feedback, str(previous) if (previous / "assets").is_dir() else row["project"], row["id"]))
                save_project(db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone())
        elif action == "retry_production" and row["status"] in ("production_review", "blocked", "review"):
            feedback = body.get("feedback", "").strip()
            if not feedback:
                raise ValueError("请填写美术或动画修改意见。")
            version = approved_ui_version(row)
            if not version:
                raise ValueError("当前项目没有已批准的 UI，不能单独返工素材；请先退回 UI 设计。")
            run = production_run_path(row, version)
            approval = run / "approval.json"
            retry_archive = run / "retry-history" / str(int(time.time() * 1000))
            retry_archive.mkdir(parents=True, exist_ok=True)
            if approval.is_file():
                shutil.copy2(approval, retry_archive / "previous-approval.json")
                approval.unlink()
            write_json(retry_archive / "request.json", {
                "schema": 1, "version": version, "requestedAt": now_iso(),
                "sourceStage": row["status"], "feedback": feedback,
            })
            if row["status"] == "review":
                save_review(row, "返工", "用户将当前构建退回素材制作。",
                            defects=[feedback], retest=[feedback])
                record_run(row, "review", "用户退回素材制作：" + feedback, "failed")
            status, note = "production_queued", "已退回美术、动画和音效制作，将按修改意见重新交付。"
            db.execute("UPDATE jobs SET status=?,note=?,feedback=? WHERE id=?",
                       (status, note, (row["feedback"] + "\n素材返工：" + feedback).strip(), row["id"]))
        elif action == "run_ui_asset_qa" and row["status"] in ("production_review", "blocked", "review"):
            version = approved_ui_version(row)
            if not version:
                raise ValueError("当前项目没有已批准的 UI，不能补做 UI 素材 QA。")
            production = Path(row["root"]) / "03_assets" / version / "production"
            if not production.is_dir() or not (production / "required-assets.json").is_file():
                raise ValueError("正式素材合同还未完成。请继续素材制作，交付后会自动执行 QA。")
            run = production_run_path(row, version)
            run.mkdir(parents=True, exist_ok=True)
            approval = run / "approval.json"
            if approval.is_file():
                archive = run / "retry-history" / str(int(time.time() * 1000))
                archive.mkdir(parents=True, exist_ok=True)
                shutil.copy2(approval, archive / "previous-approval.json")
                approval.unlink()
            write_json(run / "ui-asset-qa-request.json", {
                "schema": 1, "version": version, "requestedAt": now_iso(),
                "sourceStage": row["status"], "reuseExistingArt": True,
                "reason": "为旧生产包补做开发前 UI 素材拼装验收",
            })
            status = "production_queued"
            note = f"{version} 正在复用现有正式素材补做 UI 素材 QA；不会重做 UI 或从头开发。"
            db.execute("UPDATE jobs SET status=?,note=?,auto_retries=0 WHERE id=?",
                       (status, note, row["id"]))
        elif action == "repair_ui_asset_qa" and row["status"] in ("production_review", "blocked", "review"):
            version = approved_ui_version(row) or current_ui_version(row)
            if not version:
                raise ValueError("当前项目没有可返修的 UI 版本。")
            qa_report = read_json(
                Path(row["root"]) / "03_assets" / version / "qa" / "ui-asset-qa.json"
            )
            if not isinstance(qa_report, dict) or qa_report.get("passed") is not False:
                raise ValueError("当前没有一份未通过且可执行的 UI 素材 QA 报告。")
            gate_asset_ids = ui_asset_qa_gate_asset_ids(qa_report)
            if len(gate_asset_ids) > UI_ASSET_QA_AUTO_REPAIR_MAX_TARGETS:
                raise ValueError(
                    f"本次涉及 {len(gate_asset_ids)} 个 blocking/major 素材，超过自动返修上限 "
                    f"{UI_ASSET_QA_AUTO_REPAIR_MAX_TARGETS} 个。请先人工确认范围，平台不会整批重做。"
                )
            run = production_run_path(row, version)
            marker = run / "ui-asset-qa-auto-repair.json"
            marker_data = read_json(marker) or {}
            marker_attempts = int(marker_data.get("attempts", 0) or 0)
            if marker_attempts >= UI_ASSET_QA_AUTO_REPAIR_MAX_ATTEMPTS:
                raise ValueError(
                    "本 UI 版本已经执行过一次 QA 自动返修。为避免重复生成，"
                    "请在具体素材上提交明确修改意见，或调整 UI 后生成新版本。"
                )
            _, run, archive, request = queue_ui_asset_qa_repair(
                row, qa_report, source_stage=row["status"], automatic=False,
            )
            write_json(marker, {
                "schema": 1, "attempts": marker_attempts + 1,
                "maxAttempts": UI_ASSET_QA_AUTO_REPAIR_MAX_ATTEMPTS,
                "maxTargets": UI_ASSET_QA_AUTO_REPAIR_MAX_TARGETS,
                "queuedAt": now_iso(), "manual": True,
                "qaFingerprint": request["qaFingerprint"],
                "qaGateSignature": request["qaGateSignature"],
                "request": archive.relative_to(run).as_posix() + "/request.json",
                "targetCount": len(request["repairTargets"]),
            })
            status = "production_queued"
            note = (
                f"已按 UI 素材 QA 的 {len(request['repairTargets'])} 个指定目标安排返修；"
                "未列出的素材保持不变，完成后自动复验。"
            )
            db.execute("UPDATE jobs SET status=?,note=? WHERE id=?", (status, note, row["id"]))
        elif action == "approve" and row["status"] == "review":
            if (project_production_mode(row) == "standard"
                    and development_build_mode(row) == "graybox"):
                raise ValueError("当前是灰盒验证版本。请使用“灰盒通过，进入 UI 设计”，不能把灰盒直接作为正式游戏完成验收。")
            require_development_inputs(row)
            require_gameplay_regression(row)
            run, engine, build, qa = folders(row)
            if not (qa / "test.log").is_file() or not (qa / "review.json").is_file() or not (build / "game" / "index.html").is_file():
                raise ValueError("缺少该版本的构建或测试报告。")
            save_review(row, "通过", "用户已完成最终试玩并批准该构建。", retest=[])
            handoff = Path(row["root"]) / "09_marketing" / f"build-{row['attempt']:03d}"
            handoff.mkdir(parents=True, exist_ok=True)
            project_root = Path(row["root"])
            files = [build / "game" / "index.html", qa / "review.json", qa / "test.log",
                     qa / "preview.png", qa / "preview.webm", run / "input-manifest.json", run / "result.json",
                     *(qa / name for name in gameplay_qa.EVIDENCE)]
            write_json(handoff / "handoff.json", {
                "schema": 1, "project": row["title"], "build": f"build-{row['attempt']:03d}",
                "approved_at": now_iso(),
                "files": [file.relative_to(project_root).as_posix() for file in files if file.is_file()]
            })
            save_project(row, approved=True)
            status, note = "done", "已通过你的最终验收，运营交接单已保存。"
            db.execute("UPDATE jobs SET status=?, note=? WHERE id=?", (status, note, row["id"]))
            record_run(row, "done", note, "passed", approved_at=now_iso())
            project_completed = True
        elif action in ("retry", "retry_development", "retry_graybox") and row["status"] in ("review", "blocked"):
            feedback = body.get("feedback", "").strip()
            retry_mode = (
                "graybox"
                if action == "retry_graybox" or (
                    action == "retry_development" and development_build_mode(row) == "graybox"
                )
                else "standard"
            )
            if row["status"] == "review" and not feedback and action != "retry_graybox":
                raise ValueError("请填写需要修改的问题。")
            if row["status"] == "review":
                save_review(row, "返工", "用户退回当前构建。", defects=[feedback], retest=[feedback])
                record_run(row, "review", "用户退回：" + feedback, "failed")
            ui_version = current_ui_version(row)
            ui_failure = read_json(ui_run_path(row, ui_version) / "failure.json") if ui_version else {}
            if action not in ("retry_development", "retry_graybox") and row["status"] == "blocked" and (
                    (ui_failure or {}).get("stage") == "ui_pages_design"):
                if not feedback:
                    raise ValueError("请填写需要调整的 UI 内容。")
                save_ui_task_request(row, ui_version, feedback, body.get("referenceMode", "element"))
                status, note = "ui_pages_queued", "完整 UI 验收未通过；已保留现有页面并按缺陷重新派发。"
                db.execute("UPDATE jobs SET status=?,note=?,feedback=?,auto_retries=0 WHERE id=?",
                           (status, note, (row["feedback"] + "\nUI 返工：" + feedback).strip(), row["id"]))
            else:
                missing = None if retry_mode == "graybox" and approved_level_version(row) else missing_development_stage(row)
                if missing:
                    status = missing
                    note = (
                        "当前 PRD 的关卡方案尚未通过，已重新安排关卡策划；通过后才会依次进入 UI、素材和开发。"
                        if missing == "level_queued" else
                        "当前构建缺少已批准 UI，已先退回 UI 设计；UI 和素材依次确认后才会重新开发。"
                        if missing == "ui_queued" else
                        "当前构建缺少已批准素材，已先退回素材制作；确认素材后才会重新开发。"
                    )
                    if missing == "production_queued":
                        production_version = approved_ui_version(row)
                        production_run = production_run_path(row, production_version) if production_version else None
                        previous_approval = production_run / "approval.json" if production_run else None
                        if previous_approval and previous_approval.is_file():
                            migration_archive = production_run / "retry-history" / str(int(time.time() * 1000))
                            migration_archive.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(previous_approval, migration_archive / "previous-approval.json")
                            previous_approval.unlink()
                            write_json(migration_archive / "request.json", {
                                "schema": 1, "version": production_version,
                                "requestedAt": now_iso(), "sourceStage": row["status"],
                                "feedback": "补做素材 Agent 九宫格逐页分析并锁定渲染合同。",
                            })
                    db.execute("UPDATE jobs SET status=?,note=?,feedback=?,auto_retries=0 WHERE id=?",
                               (status, note, feedback or row["feedback"], row["id"]))
                else:
                    mode = retry_mode
                    status = "queued"
                    note = "已安排纯灰盒测试；本轮不接入正式 UI、美术、动画和音效。" if mode == "graybox" else "已安排新一轮制作。"
                    run, current_workspace, _, _ = folders(row)
                    previous = current_workspace if (run / "result.json").is_file() else Path(row["project"])
                    db.execute("UPDATE jobs SET status=?,note=?,attempt=attempt+1,feedback=?,auto_retries=0,project=? WHERE id=?",
                               (status, note, feedback or row["feedback"], str(previous) if (previous / "assets").is_dir()
                                else row["project"], row["id"]))
            next_row = db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone()
            if next_row["status"] == "queued":
                write_development_mode(next_row, retry_mode)
            save_project(next_row)
        else:
            raise ValueError("当前状态不支持此操作。")
        db.execute("INSERT INTO events VALUES (?,?,?,?)", (row["id"], time.time(), status, note))
        finished = db.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone()
        history = [dict(event) for event in db.execute(
            "SELECT time,status,note FROM events WHERE job=? ORDER BY rowid", (row["id"],)
        )]
        write_project_archive(finished, history)
        if project_completed:
            generate_project_summary(finished, history)
            build_name = f"build-{finished['attempt']:03d}"
            handoff_file = Path(finished["root"]) / "09_marketing" / build_name / "handoff.json"
            handoff = read_json(handoff_file) or {}
            summary_files = [
                f"09_marketing/{build_name}/PROJECT-SUMMARY.md",
                f"09_marketing/{build_name}/PROJECT-SUMMARY.json",
                f"09_marketing/{build_name}/PROJECT-ARCHIVE.json",
                f"09_marketing/{build_name}/CONTENT-SOURCE.md",
            ]
            handoff["files"] = list(dict.fromkeys([*(handoff.get("files") or []), *summary_files]))
            write_json(handoff_file, handoff)

    def record_product_chat(self, body):
        """Generate a new PRD version from product chat without holding the database lock."""
        with closing(connect()) as read_db:
            row = read_db.execute("SELECT * FROM jobs WHERE id=?", (body["id"],)).fetchone()
        if not row or str(row["attempt"]) != body.get("attempt"):
            raise ValueError("项目版本已更新，请刷新。")
        version = body.get("version", "").strip()
        target = body.get("target", "").strip()
        message = body.get("message", "").strip()
        if target != "prd" or (version != "draft" and not re.fullmatch(r"v\d+\.\d+", version)):
            raise ValueError("产品文案对话对象无效，请刷新后重试。")
        if not message or len(message) > 2000:
            raise ValueError("请输入不超过 2000 字的修改意见。")
        if row["status"] in PRD_BUSY_STATUSES:
            raise ValueError("当前任务正在执行，请等待进入确认或待处理状态后再修改产品文案。")
        source = Path(row["root"]) / "01_product" / "prd" / version / "PRD.md"
        if version != "draft" and not source.is_file():
            raise ValueError("所选 PRD 版本不存在，请刷新后重试。")
        if version == "draft" and row["status"] != "product_draft":
            raise ValueError("项目已经有 PRD，请刷新后基于最新版本继续沟通。")
        staged_reference = stage_conversation_attachment(row, body.get("reference", ""))
        attachment = (staged_reference.relative_to(Path(row["root"])).as_posix()
                      if staged_reference else "")
        expected_current = latest_prd_version(row)
        new_version = next_prd_version(row)
        initial_direction = project_profile_instruction(row) + "\n用户想做的游戏：" + message
        with TASK_PROCESS_LOCK:
            CANCELLED_TASKS.discard(row["id"])
        TASK_CONTEXT.job_id = row["id"]
        try:
            brief = (self.generate_proposal({"direction": initial_direction})["brief"] if version == "draft"
                     else generate_prd_revision(row, version, message, staged_reference))
        except TaskCancelled as error:
            raise ValueError("任务已手动停止，本轮未生成新版本。") from error
        finally:
            with TASK_PROCESS_LOCK:
                ACTIVE_TASK_PROCESSES.pop(row["id"], None)
                CANCELLED_TASKS.discard(row["id"])
            if getattr(TASK_CONTEXT, "job_id", None) == row["id"]:
                del TASK_CONTEXT.job_id
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT * FROM jobs WHERE id=?", (body["id"],)).fetchone()
            if (not current or str(current["attempt"]) != body.get("attempt")
                    or latest_prd_version(current) != expected_current):
                raise ValueError("产品文案版本已变化，本次结果未写入，请基于最新版本重新发送。")
            self.apply_action(db, {
                "id": current["id"], "attempt": str(current["attempt"]), "action": "revise_prd",
                "brief": brief, "feedback": message,
            })
            response = (f"已根据本轮沟通生成并归档 {new_version} PRD 草稿；"
                        "可继续对话修改，确认后会先进入关卡策划。" if version == "draft" else
                        f"已基于 {version} 应用本轮意见，生成并归档 {new_version}；"
                        "旧版本继续保留，确认当前 PRD 后会先进入关卡策划。")
            append_conversation(current, "product", new_version, target, "user", message,
                                "revision_created", attachment)
            append_conversation(current, "product", new_version, target, "agent", response,
                                "revision_created")
            refresh_project_archive(db, current["id"])
        set_main_agent_runtime(
            "completed", "产品文案新版本已生成",
            f"{new_version} 已归档，等待继续修改或确认后进入 UI。",
        )
        return {"ok": True, "prdVersion": new_version}

    def record_chat(self, db, body):
        row = db.execute("SELECT * FROM jobs WHERE id=?", (body["id"],)).fetchone()
        if not row or str(row["attempt"]) != body.get("attempt"):
            raise ValueError("项目版本已更新，请刷新。")
        scope = body.get("scope", "")
        version = body.get("version", "").strip()
        target = body.get("target", "").strip()
        message = body.get("message", "").strip()
        reference_mode = body.get("referenceMode", "element")
        repair_method = body.get("repairMethod", "auto")
        if scope not in ("product", "ui", "asset", "production", "development", "qa", "final") or not version or not target:
            raise ValueError("对话对象无效，请刷新后重试。")
        if not message or len(message) > 2000:
            raise ValueError("请输入不超过 2000 字的修改意见。")
        response = "意见已保存。"
        status = "recorded"
        staged_reference = stage_conversation_attachment(row, body.get("reference", ""))
        attachment = staged_reference.relative_to(Path(row["root"])).as_posix() if staged_reference else ""
        if scope == "asset":
            if row["status"] not in ("production_review", "review", "done", "blocked"):
                raise ValueError("当前任务正在执行，请等待完成后再返修素材。")
            request = queue_asset_repair(row, target, message, attachment, repair_method)
            repair_label = ASSET_REPAIR_METHODS[repair_method][0]
            response = (f"已按“{repair_label}”创建 {target} 的单素材返修任务；"
                        "原图、意见、修复方式和参考图会归档，完成后生成新修订版本。")
            status = "revision_queued"
            note = f"素材 {target} 已提交返修，等待美术 Agent 生成新版本。"
            db.execute("UPDATE jobs SET status='asset_repair_queued',note=?,auto_retries=0 WHERE id=?",
                       (note, row["id"]))
            db.execute("INSERT INTO events VALUES (?,?,?,?)",
                       (row["id"], time.time(), "asset_repair_queued", note))
        elif scope == "ui":
            feedback = f"针对【{target}】的修改意见：{message}"
            action = None
            if target == "reference" and row["status"] == "ui_reference_review":
                action = "retry_ui_reference"
            elif target != "reference" and row["status"] == "ui_review":
                action = "retry_ui"
            if action:
                self.apply_action(db, {
                    "id": row["id"], "attempt": str(row["attempt"]), "action": action,
                    "feedback": feedback, "reference": str(staged_reference or ""),
                    "referenceMode": reference_mode,
                })
                response = "已按这条意见创建 UI 修改任务，生成结果会进入新的版本记录。"
                status = "revision_queued"
            else:
                response = "意见已绑定到当前图片；当前阶段暂不启动返工，后续修改时会保留这条记录。"
        elif scope == "product":
            raise ValueError("请刷新页面后重新发送产品文案修改意见。")
        elif scope in ("development", "qa") and row["status"] in PRD_BUSY_STATUSES:
            queue_size = queue_development_change(
                row, scope, version, target, message, attachment,
            )
            response = (
                f"当前 {version} 正在执行；这条要求已加入下一构建队列（共 {queue_size} 条），"
                "当前任务结束后会自动基于同一 Cocos 工程增量开发，无需再次提交。"
            )
            status = "execution_pending"
        elif scope in ("development", "qa") and row["status"] in ("blocked", "review"):
            next_build = f"build-{row['attempt'] + 1:03d}"
            graybox = development_build_mode(row) == "graybox"
            feedback = (
                f"基于现有 build-{row['attempt']:03d} 和当前 Cocos 工程继续灰盒增量修改；"
                f"只调整玩法、关卡、数值、状态和操作，保持灰阶程序图形与静音，不接入正式 UI、美术、动画和音效。\n{message}"
                if graybox else
                f"基于现有 build-{row['attempt']:03d} 和当前 Cocos 工程增量修改；"
                f"保留未提及的 UI、美术、动画、音效与已完成功能。\n{message}"
            )
            self.apply_action(db, {
                "id": row["id"], "attempt": str(row["attempt"]),
                "action": "retry_graybox" if graybox else "retry_development", "feedback": feedback,
            })
            response = (f"灰盒修改要求已保存并自动创建 {next_build}。本轮继续使用灰阶程序图形和静音，"
                        "只打磨玩法与关卡，完成后重新执行灰盒 QA。" if graybox else
                        f"修改要求已保存并自动创建 {next_build}。开发 Agent 将复用当前 Cocos 工程，"
                        "只做本次玩法和关卡增量修改，完成后自动构建并验收。")
            status = "execution_queued"
        else:
            response = "沟通内容已绑定到当前阶段和构建版本，并纳入项目归档；需要重新执行时请使用该阶段的退回或重试操作。"
        conversation_method = repair_method if scope == "asset" else ""
        append_conversation(row, scope, version, target, "user", message, status, attachment,
                            conversation_method)
        append_conversation(row, scope, version, target, "agent", response, status,
                            repair_method=conversation_method)
        refresh_project_archive(db, row["id"])


class PlayHandler(Handler):
    def do_GET(self):
        if not self.path.startswith("/play/"):
            return self.send_error(404)
        SimpleHTTPRequestHandler.do_GET(self)

    def do_HEAD(self):
        if not self.path.startswith("/play/"):
            return self.send_error(404)
        SimpleHTTPRequestHandler.do_HEAD(self)

    def do_POST(self):
        self.send_error(405)


class ExclusiveThreadingHTTPServer(ThreadingHTTPServer):
    """Prevent two Windows processes from serving different databases on one Studio port."""
    allow_reuse_address = False

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def resolve_windows_studio_port(port=None):
    command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
               str(ROOT / "scripts" / "restart-studio-server.ps1"), "-ResolvePort"]
    if port is not None:
        command.extend(("-Port", str(port)))
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True,
                            errors="replace", timeout=45, creationflags=subprocess.CREATE_NO_WINDOW)
    match = re.fullmatch(r"(\d+) (running|available)", result.stdout.strip())
    if result.returncode or not match:
        raise RuntimeError(result.stderr.strip() or "无法确定造趣的本地端口。")
    return int(match.group(1)), match.group(2) == "running"


def main():
    global PORT, PLAY_PORT
    parser = argparse.ArgumentParser()
    parser.add_argument("--browser", action="store_true", help="use the local HTTP interface without the Windows shell")
    parser.add_argument("--shell-only", action="store_true", help="open the Windows shell for an existing Studio server")
    args = parser.parse_args()
    if os.name == "nt" and not os.getenv("STUDIO_PORT"):
        PORT, _ = resolve_windows_studio_port()
        PLAY_PORT = PORT + 1
    if args.shell_only:
        if os.name != "nt":
            raise RuntimeError("--shell-only is only available on Windows")
        if not resolve_windows_studio_port(PORT)[1]:
            raise RuntimeError(f"没有找到正在运行的造趣后台（端口 {PORT}）。")
        import webview
        webview.create_window(
            "造趣工作室", f"http://127.0.0.1:{PORT}",
            width=1280, height=850, min_size=(900, 620),
        )
        webview.start(gui="edgechromium")
        return
    native = not args.browser and os.name == "nt"
    worker_enabled = os.environ.get("STUDIO_DISABLE_WORKER") != "1"
    if native:
        import webview
    server = None
    try:
        server = ExclusiveThreadingHTTPServer(("127.0.0.1", PORT), Handler)
        play_server = ExclusiveThreadingHTTPServer(("127.0.0.1", PLAY_PORT), PlayHandler)
    except OSError as error:
        if server is not None:
            server.server_close()
        if getattr(error, "winerror", None) == 10048 or error.errno in (48, 98, 10048):
            if os.name == "nt":
                try:
                    _, running = resolve_windows_studio_port(PORT)
                except RuntimeError:
                    running = False
                if running:
                    print(f"造趣工作室已经在 http://127.0.0.1:{PORT} 运行，请使用现有窗口。", flush=True)
                    if args.browser:
                        webbrowser.open(f"http://127.0.0.1:{PORT}")
                    return
            raise SystemExit(f"造趣端口 {PORT} 或 {PLAY_PORT} 已被占用。请重新运行启动器，或设置 STUDIO_PORT。") from error
        raise
    with closing(connect()) as db, db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        db.execute("""CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY, title TEXT, brief TEXT, project TEXT, cocos TEXT, design TEXT,
            status TEXT, note TEXT, attempt INTEGER, feedback TEXT, auto_retries INTEGER, root TEXT
        )""")
        db.execute("CREATE TABLE IF NOT EXISTS events (job TEXT, time REAL, status TEXT, note TEXT)")
        ensure_marketing_schema(db)
        migrate_raw_failure_notes(db)
        migrate_asset_repair_failure_conversations(db)
        migrate_completed_graybox_gates(db)
        if worker_enabled:
            for row in db.execute("SELECT id FROM jobs WHERE status IN ('level_design','main_review_level','ui_design','ui_pages_design','main_review_ui','art_design','asset_qa','main_review_art','motion_design','main_review_motion','audio_design','main_review_audio','develop','main_review_develop','build','test','main_review_qa')").fetchall():
                note = "上次制作被中断，可重新排队。"
                db.execute("UPDATE jobs SET status='blocked', note=? WHERE id=?", (note, row["id"]))
                db.execute("INSERT INTO events VALUES (?,?,?,?)", (row["id"], time.time(), "blocked", note))
    threading.Thread(target=play_server.serve_forever, daemon=True).start()
    if worker_enabled:
        threading.Thread(target=worker, daemon=True).start()
    print(f"小游戏制作台  http://127.0.0.1:{PORT}", flush=True)
    try:
        if native:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            webview.create_window("造趣工作室", f"http://127.0.0.1:{PORT}", width=1280, height=850, min_size=(900, 620))
            webview.start(gui="edgechromium")
        else:
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if native:
            server.shutdown()
        server.server_close()
        play_server.shutdown()
        play_server.server_close()


if __name__ == "__main__":
    main()
