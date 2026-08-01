"""PublishJob domain entity — 一次发布任务 (方案 A, 独立于 ArticleTask 状态机).

三阶段流水线 (2026-08-01 扩展):
  preprocess → render → publish
每个子阶段独立有 PENDING/RUNNING/SUCCESS/FAILED 四状态, 顶层 status 由子状态派生。

状态机 (子阶段):
  preprocess: PENDING → RUNNING → SUCCESS | FAILED
  render:     PENDING → RUNNING → SUCCESS | FAILED (前置: preprocess SUCCESS)
  publish:    PENDING → RUNNING → SUCCESS | FAILED (前置: render SUCCESS)

重做规则:
  重跑 preprocess → 自动重置 render/publish 子状态 (PENDING, 清产物/error)
  重跑 render → 自动重置 publish 子状态
  重跑 publish → 仅重置自身 (渲染产物保留)

挂在 ``article_version_id`` 上; ``task_id`` 冗余存 (version→task), 让进度事件
挂 task 的 WS 流 (``/ws/tasks/{task_id}``) —— task COMPLETED 后 WS 仍连,
PUBLISH_* 事件可达。可重复 = 一个 version 可有多条 PublishJob。
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.domain.shared.aggregate import AggregateRoot
from app.domain.shared.errors import IllegalStateTransition, ValidationError


# ---- 顶层状态 (向后兼容 — 老 client 仍读这 5 值) ----
PUBLISH_JOB_STATUSES = frozenset(
    {"PENDING", "RUNNING", "AWAITING_CONFIRM", "PUBLISHED", "FAILED"}
)

# ---- 子阶段状态值 ----
SUBSTAGE_STATUSES = frozenset({"PENDING", "RUNNING", "SUCCESS", "FAILED"})


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(kw_only=True)
class PublishJob(AggregateRoot):
    article_version_id: uuid.UUID
    task_id: uuid.UUID  # 冗余 (version→task), 事件挂 task WS 流用
    platform: str = "wechat"
    theme_id: str = "moyu-green"
    status: str = "PENDING"  # 顶层状态, 由 _derive_top_status 派生

    # ---- 老字段 (保留 — 用于 render 阶段产物) ----
    prepared_markdown: str | None = None  # preprocess 阶段产出 (mermaid 处理后 MD), render 阶段消费
    preview_html: str | None = None  # render 阶段产出, 前端预览
    beautify_annotations: dict[str, Any] | None = None  # render 阶段 LLM 美化标注 (主题无关)
    cover_src: str | None = None
    media_id: str | None = None  # publish 阶段成功后的草稿 media_id

    error_code: str | None = None  # 顶层最新失败 (任一阶段)
    error_message: str | None = None
    celery_task_id: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None

    # ---- preprocess 子阶段 ----
    preprocess_status: str = "PENDING"
    preprocess_started_at: datetime | None = None
    preprocess_finished_at: datetime | None = None
    preprocess_images_count: int = 0
    preprocess_images_failed: int = 0
    preprocess_errors: list[dict[str, Any]] = field(default_factory=list)
    preprocess_output_dir: str | None = None
    preprocess_error_code: str | None = None
    preprocess_error_message: str | None = None

    # ---- render 子阶段 (theme_id/preview_html/prepared_markdown/beautify_annotations 复用老字段) ----
    render_status: str = "PENDING"
    render_started_at: datetime | None = None
    render_finished_at: datetime | None = None
    render_error_code: str | None = None
    render_error_message: str | None = None

    # ---- publish 子阶段 (media_id 复用老字段) ----
    publish_status: str = "PENDING"
    publish_started_at: datetime | None = None
    publish_finished_at: datetime | None = None
    publish_error_code: str | None = None
    publish_error_message: str | None = None

    def __post_init__(self) -> None:
        # 顶层 status 由子状态派生 (用户可能传了 status 参数, 但通常 = "PENDING"; 我们覆盖它)
        for field_name in (
            "preprocess_status",
            "render_status",
            "publish_status",
        ):
            value = getattr(self, field_name)
            if value not in SUBSTAGE_STATUSES:
                raise ValueError(
                    f"{field_name} must be one of {sorted(SUBSTAGE_STATUSES)} (got {value})"
                )
        self.status = self._derive_top_status()

    # ---------- 状态派生 ----------
    def _derive_top_status(self) -> str:
        """由三子阶段派生顶层 status (单一权威, 写入 self.status 时调)。

        派生规则 (优先级从高到低):
          任一子 RUNNING          → RUNNING
          publish SUCCESS         → PUBLISHED
          任一子 FAILED            → FAILED (保留失败信息, 待重做覆盖)
          render SUCCESS          → AWAITING_CONFIRM (等用户确认发布)
          否则 (全 PENDING/初始)   → PENDING
        """
        for sub in (
            self.preprocess_status,
            self.render_status,
            self.publish_status,
        ):
            if sub == "RUNNING":
                return "RUNNING"
        if self.publish_status == "SUCCESS":
            return "PUBLISHED"
        if (
            self.preprocess_status == "FAILED"
            or self.render_status == "FAILED"
            or self.publish_status == "FAILED"
        ):
            return "FAILED"
        if self.render_status == "SUCCESS":
            return "AWAITING_CONFIRM"
        return "PENDING"

    def _refresh_top_status(self) -> None:
        self.status = self._derive_top_status()

    # ---------- 阶段依赖校验 ----------
    def can_run_preprocess(self) -> bool:
        """preprocess 可重做: 无前置依赖 (允许从任意状态重做)。"""
        return self.preprocess_status != "RUNNING"

    def can_run_render(self) -> bool:
        """render 前置: preprocess 必须 SUCCESS。"""
        return self.preprocess_status == "SUCCESS" and self.render_status != "RUNNING"

    def can_run_publish(self) -> bool:
        """publish 前置: preprocess + render 都必须 SUCCESS。"""
        return (
            self.preprocess_status == "SUCCESS"
            and self.render_status == "SUCCESS"
            and self.publish_status != "RUNNING"
        )

    # ---------- mark_*: preprocess ----------
    def mark_preprocess_running(self) -> None:
        """PENDING/FAILED/SUCCESS → RUNNING。允许重做, 自动 reset render+publish。"""
        if self.preprocess_status == "RUNNING":
            return  # 幂等
        self.preprocess_status = "RUNNING"
        self.preprocess_started_at = _now()
        self.preprocess_finished_at = None
        self.preprocess_error_code = None
        self.preprocess_error_message = None
        # 重做 preprocess → 自动 reset render/publish 状态 (清产物)
        self._reset_render_and_publish()
        self._refresh_top_status()

    def mark_preprocess_success(
        self,
        *,
        prepared_markdown: str,
        images_count: int,
        images_failed: int,
        errors: list[dict[str, Any]],
        output_dir: str,
    ) -> None:
        if self.preprocess_status != "RUNNING":
            raise IllegalStateTransition(
                f"mark_preprocess_success only allowed in RUNNING (got {self.preprocess_status})"
            )
        self.preprocess_status = "SUCCESS"
        self.preprocess_finished_at = _now()
        self.preprocess_images_count = images_count
        self.preprocess_images_failed = images_failed
        self.preprocess_errors = list(errors)
        self.preprocess_output_dir = output_dir
        # 准备 MD 留给 render 阶段
        self.prepared_markdown = prepared_markdown
        # 成功 → 清顶层失败信息 (如果之前有)
        if self.error_code and self.error_code.startswith("PREPROCESS_"):
            self.error_code = None
            self.error_message = None
        self._refresh_top_status()

    def mark_preprocess_failed(self, *, code: str, message: str) -> None:
        """RUNNING/FAILED/SUCCESS → FAILED (允许从已 SUCCESS 重做)。"""
        self.preprocess_status = "FAILED"
        self.preprocess_finished_at = _now()
        self.preprocess_error_code = code
        self.preprocess_error_message = message
        self.error_code = f"PREPROCESS_{code}"
        self.error_message = message[:500]
        self._refresh_top_status()

    # ---------- mark_*: render ----------
    def mark_render_running(self) -> None:
        """Render 前置校验由 caller (command/worker) 做; 这里只翻状态。"""
        if self.render_status == "RUNNING":
            return
        self.render_status = "RUNNING"
        self.render_started_at = _now()
        self.render_finished_at = None
        self.render_error_code = None
        self.render_error_message = None
        # 重做 render → reset publish (HTML 变了, 草稿失效)
        self._reset_publish_only()
        self._refresh_top_status()

    def mark_render_success(self, *, preview_html: str, theme_id: str | None = None) -> None:
        if self.render_status != "RUNNING":
            raise IllegalStateTransition(
                f"mark_render_success only allowed in RUNNING (got {self.render_status})"
            )
        self.render_status = "SUCCESS"
        self.render_finished_at = _now()
        self.preview_html = preview_html
        if theme_id is not None:
            self.theme_id = theme_id
        if self.error_code and self.error_code.startswith("RENDER_"):
            self.error_code = None
            self.error_message = None
        self._refresh_top_status()

    def mark_render_failed(self, *, code: str, message: str) -> None:
        self.render_status = "FAILED"
        self.render_finished_at = _now()
        self.render_error_code = code
        self.render_error_message = message
        self.error_code = f"RENDER_{code}"
        self.error_message = message[:500]
        self._refresh_top_status()

    # ---------- mark_*: publish ----------
    def mark_publish_running(self) -> None:
        if self.publish_status == "RUNNING":
            return
        self.publish_status = "RUNNING"
        self.publish_started_at = _now()
        self.publish_finished_at = None
        self.publish_error_code = None
        self.publish_error_message = None
        self._refresh_top_status()

    def mark_publish_success(self, *, media_id: str) -> None:
        if self.publish_status != "RUNNING":
            raise IllegalStateTransition(
                f"mark_publish_success only allowed in RUNNING (got {self.publish_status})"
            )
        self.publish_status = "SUCCESS"
        self.publish_finished_at = _now()
        self.media_id = media_id
        if self.error_code and self.error_code.startswith("PUBLISH_"):
            self.error_code = None
            self.error_message = None
        self._refresh_top_status()

    def mark_publish_failed(self, *, code: str, message: str) -> None:
        self.publish_status = "FAILED"
        self.publish_finished_at = _now()
        self.publish_error_code = code
        self.publish_error_message = message
        self.error_code = f"PUBLISH_{code}"
        self.error_message = message[:500]
        self._refresh_top_status()

    # ---------- 辅助: rerender_preview (切主题时只更新 HTML, 状态不变) ----------
    def rerender_preview(self, *, preview_html: str, theme_id: str) -> None:
        """AWAITING_CONFIRM 下切主题: 只更新 preview_html + theme_id (状态不变)。

        切主题只重跑主题渲染 (设计 §4.2 ①层), 不碰 LLM 美化标注。
        """
        if self.status not in {"AWAITING_CONFIRM"}:
            raise IllegalStateTransition(
                f"rerender only allowed in AWAITING_CONFIRM (got {self.status})",
                details={"status": self.status, "allowed": ["AWAITING_CONFIRM"]},
            )
        self.preview_html = preview_html
        self.theme_id = theme_id

    # ---------- 重置辅助 ----------
    def _reset_render_and_publish(self) -> None:
        """重做 preprocess 时调: 清 render/publish 状态 + 产物。"""
        self.render_status = "PENDING"
        self.render_started_at = None
        self.render_finished_at = None
        self.render_error_code = None
        self.render_error_message = None
        self.preview_html = None  # render 产物失效
        self.prepared_markdown = None  # 由 preprocess 重写
        self.beautify_annotations = None  # 美化标注跟随 render 失效
        self._reset_publish_only()

    def _reset_publish_only(self) -> None:
        """重做 render 或 preprocess 时调: 清 publish 状态 + 产物。"""
        self.publish_status = "PENDING"
        self.publish_started_at = None
        self.publish_finished_at = None
        self.publish_error_code = None
        self.publish_error_message = None
        self.media_id = None
        # 顶层 finished_at 也清 (job 还没真正完结)
        self.finished_at = None

    # ---------- 不变式校验 (供 command 调用) ----------
    def assert_can_run_render(self) -> None:
        if not self.can_run_render():
            raise ValidationError(
                "render 前置: preprocess 必须 SUCCESS",
                details={
                    "preprocess_status": self.preprocess_status,
                    "render_status": self.render_status,
                },
            )

    def assert_can_run_publish(self) -> None:
        if not self.can_run_publish():
            raise ValidationError(
                "publish 前置: preprocess + render 都必须 SUCCESS",
                details={
                    "preprocess_status": self.preprocess_status,
                    "render_status": self.render_status,
                    "publish_status": self.publish_status,
                },
            )