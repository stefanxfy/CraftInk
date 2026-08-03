"""mermaid → PNG (本地 mmdc subprocess).

参考 md-mermaid2img-skill ``convert.py``: 公众号参数 (``-w 1200 -s 2 -b white``，
中文字体)，失败保留原码。产物存 ``~/.craftInk/articles/<id>/images/`` (design §4.3)。

**Chrome 解析** (复用 convert.py 的 -p 模式): mmdc 默认下载 puppeteer 自带
Chrome, 用户本机常无; 改用系统 Chrome —— 优先 ``~/.puppeteer-config.json``
(用户已配), 否则自动检测系统 Chrome 写 ``~/.craftink/puppeteer-config.json``。
都没有才回退 (需 ``npx puppeteer browsers install chrome-headless-shell``)。

mmdc 依赖用户本机 (headless Chromium 或系统 Chrome + 中文字体); 不可用时降级
(mermaid 块保留源码 + 警告), 不阻塞发布 (design §8.5)。
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# 匹配 ```mermaid ... ``` 围栏块
_MERMAID_RE = re.compile(r"```mermaid\s*\n(.*?)```", re.DOTALL)

# 系统 Chrome 候选路径 (darwin/win32/linux) —— 找到则生成 puppeteer-config 指向它,
# 免去下载 puppeteer 自带 Chrome。
_CHROME_PATHS: dict[str, list[str]] = {
    "darwin": [
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    ],
    "win32": [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    ],
    "linux": [
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/usr/bin/microsoft-edge",
    ],
}


def check_mmdc() -> str | None:
    """检测 mmdc 可用性, 返回可执行路径或 None。

    不自动 ``npm install`` (本地应用用户自行安装, design §4.3); 不可用由调用方降级。
    """
    return shutil.which("mmdc")


def _find_system_chrome() -> str | None:
    """检测本机已装的 Chrome/Chromium/Edge。"""
    for p in _CHROME_PATHS.get(sys.platform, []):
        if os.path.isfile(p):
            return p
    return None


def _get_puppeteer_config() -> str | None:
    """解析 mmdc 用的 puppeteer-config 路径 (指向系统 Chrome, 免下载)。

    优先 ``~/.puppeteer-config.json`` (用户已配, 复用 md-mermaid2img-skill 的约定);
    否则检测系统 Chrome 写 ``~/.craftink/puppeteer-config.json``;
    都没有返回 None (mmdc 回退 puppeteer 自带 Chrome, 需 ``npx puppeteer browsers
    install chrome-headless-shell``)。
    """
    user_cfg = Path.home() / ".puppeteer-config.json"
    if user_cfg.is_file():
        return str(user_cfg)
    chrome = _find_system_chrome()
    if not chrome:
        return None
    # 延迟 import 避免本地工作目录模块在纯单元测试路径被强拉
    from app.infrastructure.local_workspace import craftink_home

    cfg_path = craftink_home() / "puppeteer-config.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        json.dumps({"executablePath": chrome, "args": ["--no-sandbox"]}),
        encoding="utf-8",
    )
    return str(cfg_path)


def render_mermaid_blocks(
    markdown_text: str,
    out_dir: Path,
    *,
    width: int = 1200,
    scale: int = 2,
) -> tuple[str, list[Path]]:
    """把 markdown 里的 mermaid 块渲染成 PNG (存 out_dir)。

    返回 ``(new_markdown, png_paths)``。新 markdown 里 mermaid 块替换为
    ``![图 N](mermaid_NN.png)`` (相对文件名 —— resolver 用
    ``article_image_dir`` 定位, 见 WechatPublisher; 路径含
    ``<task_id>/<article_version_id>`` 两层, 2026-08-01 加 task_id 层)。
    mmdc 不可用 → 原样返回 (空 png 列表); 单块渲染失败 → 保留该块源码 (兜底,
    不丢内容)。

    ⚠️ 单块失败不抛, 但也不记录 error 详情; 若需 error 清单用
    ``render_mermaid_blocks_extended`` (2026-08-01 三阶段流水线加)。
    """
    mmdc = check_mmdc()
    if mmdc is None:
        logger.warning("mmdc 不可用, mermaid 块保留源码 (降级)")
        return markdown_text, []
    out_dir.mkdir(parents=True, exist_ok=True)

    matches = list(_MERMAID_RE.finditer(markdown_text))
    pngs: list[Path] = []
    new_md = markdown_text
    # 从后往前替换, 避免 offset 偏移
    for i, match in reversed(list(enumerate(matches))):
        n = i + 1
        code = match.group(1).strip()
        img_path = out_dir / f"mermaid_{n:02d}.png"
        if _render_one(mmdc, code, img_path, width=width, scale=scale):
            pngs.append(img_path)
            replacement = f"![图 {n}]({img_path.name})"
            new_md = new_md[: match.start()] + replacement + new_md[match.end() :]
    pngs.reverse()  # 文档序
    return new_md, pngs


def render_mermaid_blocks_extended(
    markdown_text: str,
    out_dir: Path,
    *,
    width: int = 1200,
    scale: int = 2,
) -> tuple[str, list[Path], list[dict[str, Any]]]:
    """三阶段发布流水线 preprocess 阶段用 — 收集每块渲染失败信息。

    返回 ``(new_markdown, png_paths, errors)``:
      - ``new_markdown``: 同 ``render_mermaid_blocks``
      - ``png_paths``: 成功块产出的 PNG (按文档序)
      - ``errors``: ``[{block_index, code, message}]`` 失败清单 (block_index 1-based
        文档序); mmdc 完全不可用 → 单条 ``{code: 'MMDC_UNAVAILABLE'}``

    单块失败不抛 (兜底保留源码), 但 preprocess SUCCESS 时面板可显示失败 N 张 +
    失败原因 JSON。
    """
    mmdc = check_mmdc()
    if mmdc is None:
        logger.warning("mmdc 不可用, mermaid 块保留源码 (降级)")
        return markdown_text, [], [
            {"block_index": 0, "code": "MMDC_UNAVAILABLE", "message": "mmdc not found in PATH"}
        ]
    out_dir.mkdir(parents=True, exist_ok=True)

    matches = list(_MERMAID_RE.finditer(markdown_text))
    pngs: list[Path] = []
    new_md = markdown_text
    errors: list[dict[str, Any]] = []
    # 从后往前替换, 避免 offset 偏移
    for i, match in reversed(list(enumerate(matches))):
        n = i + 1  # 1-based 文档序
        code_body = match.group(1).strip()
        img_path = out_dir / f"mermaid_{n:02d}.png"
        if _render_one(mmdc, code_body, img_path, width=width, scale=scale):
            pngs.append(img_path)
            replacement = f"![图 {n}]({img_path.name})"
            new_md = new_md[: match.start()] + replacement + new_md[match.end() :]
        else:
            # _render_one 已记 stderr; 这里补一份错误结构化记录
            errors.append(
                {
                    "block_index": n,
                    "code": "MERMAID_RENDER_FAILED",
                    "message": f"mermaid block #{n} render failed (see worker logs)",
                }
            )
    pngs.reverse()  # 文档序
    # errors 按文档序 (1-based) 排序
    errors.sort(key=lambda e: e["block_index"])
    return new_md, pngs, errors


def _render_one(mmdc: str, code: str, img_path: Path, *, width: int, scale: int) -> bool:
    """subprocess 调 mmdc 渲染单个 mermaid → PNG。成功返回 True.

    用 ``-p puppeteer-config`` 指向系统 Chrome (免下载 puppeteer 自带 Chrome)。
    """
    # mermaid 代码写临时 .mmd 文件 (mmdc -i 接文件)
    with tempfile.NamedTemporaryFile(
        "w", suffix=".mmd", delete=False, encoding="utf-8"
    ) as f:
        f.write(code + "\n")
        mmd_path = Path(f.name)
    try:
        cmd = [
            mmdc,
            "-i",
            str(mmd_path),
            "-o",
            str(img_path),
            "-w",
            str(width),
            "-s",
            str(scale),
            "-b",
            "white",
        ]
        puppeteer_cfg = _get_puppeteer_config()
        if puppeteer_cfg:
            cmd.extend(["-p", puppeteer_cfg])
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if result.returncode != 0:
            logger.warning(
                "mermaid 渲染失败 (%s): %s",
                img_path.name,
                result.stderr.strip()[:200],
            )
            return False
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("mermaid 渲染异常 (%s): %s", img_path.name, exc)
        return False
    finally:
        mmd_path.unlink(missing_ok=True)
