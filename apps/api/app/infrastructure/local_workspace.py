"""本地工作目录管理 (~/.craftInk/).

craftInk 是本地应用: 文件类产物 (mermaid PNG, 未来普通图, 渲染中间物) 存
用户本机 ``~/.craftInk/``, 不进 DB 也不进对象存储。本模块封装目录定位 +
幂等创建。

结构 (design §4.3, 2026-08-01 加 task_id 层):
  ~/.craftInk/
    articles/<task_id>/<article_version_id>/images/   # mermaid PNG + 未来普通图

测试可用 ``CRAFTINK_HOME`` 环境变量重定向到 tmp_path, 避免污染真实
``~/.craftInk``。
"""
from __future__ import annotations

import os
from pathlib import Path


def craftink_home() -> Path:
    """``~/.craftInk/`` 根目录 (不自动创建, 由各子目录按需 mkdir).

    ``CRAFTINK_HOME`` 环境变量可覆盖 (测试用)。
    """
    env = os.environ.get("CRAFTINK_HOME")
    return Path(env) if env else Path.home() / ".craftInk"


def article_image_dir(article_version_id: str, task_id: str) -> Path:
    """某版本 (某 task 下) 的图片目录
    ``~/.craftInk/articles/<task_id>/<article_version_id>/images/``, 幂等创建。

    按 ``task_id`` → ``article_version_id`` 两层下钻:
    - 同一 task 的多个 version 图分目录隔离, 互不覆盖 (review 期间也要
      显示 PNG, 不能让重排主题的 PNG 顶掉 WAITING_REVIEW 时的预览图)
    - 删 task = 删整个 ``<task_id>`` 子树, 备份/迁移按 task 为单位
    - PNG 内容跟 article_version_id 绑定 (mermaid 块代码变了 → PNG 必然变)
    """
    d = craftink_home() / "articles" / str(task_id) / str(article_version_id) / "images"
    d.mkdir(parents=True, exist_ok=True)
    return d


def article_image_path(article_version_id: str, filename: str, task_id: str) -> Path:
    """某版本某图片的完整本地路径 (父目录幂等创建)."""
    return article_image_dir(article_version_id, task_id) / filename
