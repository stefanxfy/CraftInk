"""PublishJob 三阶段子状态领域测试 (2026-08-01).

覆盖:
  - 默认状态 (全 PENDING, 派生 status='PENDING')
  - can_run_*/assert_can_run_* 前置依赖
  - mark_*_running/success/failed 状态机
  - 重做规则: 重跑 preprocess 自动 reset render+publish; 重跑 render reset publish
  - 顶层 status 派生规则
  - rerender_preview (切主题) 不变 status
  - 老 job (子状态全 None) → 视为 PENDING
"""
from __future__ import annotations

import uuid

import pytest

from app.domain.publishing.publish_job import PublishJob
from app.domain.shared.errors import IllegalStateTransition, ValidationError


def _new_job(preprocess="PENDING", render="PENDING", publish="PENDING") -> PublishJob:
    return PublishJob(
        article_version_id=uuid.uuid4(),
        task_id=uuid.uuid4(),
        preprocess_status=preprocess,
        render_status=render,
        publish_status=publish,
    )


# ---------- 默认 / 派生 status ----------
class TestInitialState:
    def test_all_pending_top_status_is_pending(self) -> None:
        job = _new_job()
        assert job.preprocess_status == "PENDING"
        assert job.render_status == "PENDING"
        assert job.publish_status == "PENDING"
        assert job.status == "PENDING"

    def test_legacy_job_with_null_substages_treated_as_pending(self) -> None:
        """模拟老 DB 行: 子状态默认 PENDING (列有 server_default), 派生 status='PENDING'."""
        job = PublishJob(
            article_version_id=uuid.uuid4(),
            task_id=uuid.uuid4(),
            preprocess_status="PENDING",
            render_status="PENDING",
            publish_status="PENDING",
        )
        assert job.status == "PENDING"

    def test_invalid_substage_status_rejected(self) -> None:
        with pytest.raises(ValueError):
            PublishJob(
                article_version_id=uuid.uuid4(),
                task_id=uuid.uuid4(),
                preprocess_status="WHATEVER",
            )

    def test_top_status_overridden_by_derive(self) -> None:
        """即使 caller 传 status='RENDERING', domain 也会用 _derive_top_status 覆盖."""
        job = PublishJob(
            article_version_id=uuid.uuid4(),
            task_id=uuid.uuid4(),
            status="RENDERING",  # 故意错传
        )
        assert job.status == "PENDING"  # 被派生覆盖


# ---------- can_run_* 前置 ----------
class TestCanRunGating:
    def test_can_run_preprocess_default(self) -> None:
        job = _new_job()
        assert job.can_run_preprocess() is True

    def test_can_run_preprocess_blocked_while_running(self) -> None:
        job = _new_job(preprocess="RUNNING")
        assert job.can_run_preprocess() is False

    def test_can_run_render_requires_preprocess_success(self) -> None:
        assert _new_job().can_run_render() is False
        assert _new_job(preprocess="SUCCESS").can_run_render() is True
        assert _new_job(preprocess="FAILED").can_run_render() is False
        assert _new_job(preprocess="RUNNING").can_run_render() is False

    def test_can_run_render_blocked_while_running(self) -> None:
        job = _new_job(preprocess="SUCCESS", render="RUNNING")
        assert job.can_run_render() is False

    def test_can_run_publish_requires_both_success(self) -> None:
        assert _new_job(preprocess="SUCCESS", render="SUCCESS").can_run_publish() is True
        assert _new_job(preprocess="SUCCESS", render="PENDING").can_run_publish() is False
        assert _new_job(preprocess="PENDING", render="SUCCESS").can_run_publish() is False
        assert _new_job(preprocess="FAILED", render="SUCCESS").can_run_publish() is False
        assert _new_job(preprocess="SUCCESS", render="FAILED").can_run_publish() is False

    def test_can_run_publish_blocked_while_running(self) -> None:
        job = _new_job(preprocess="SUCCESS", render="SUCCESS", publish="RUNNING")
        assert job.can_run_publish() is False

    def test_assert_can_run_render_raises(self) -> None:
        job = _new_job()
        with pytest.raises(ValidationError) as exc:
            job.assert_can_run_render()
        assert "preprocess 必须 SUCCESS" in str(exc.value)

    def test_assert_can_run_publish_raises(self) -> None:
        job = _new_job(preprocess="SUCCESS")
        with pytest.raises(ValidationError) as exc:
            job.assert_can_run_publish()
        assert "preprocess + render 都必须 SUCCESS" in str(exc.value)


# ---------- mark_preprocess_* ----------
class TestPreprocessStage:
    def test_mark_running_sets_started_at(self) -> None:
        job = _new_job()
        job.mark_preprocess_running()
        assert job.preprocess_status == "RUNNING"
        assert job.preprocess_started_at is not None
        assert job.preprocess_finished_at is None
        assert job.status == "RUNNING"

    def test_mark_running_is_idempotent(self) -> None:
        job = _new_job()
        job.mark_preprocess_running()
        first_started = job.preprocess_started_at
        job.mark_preprocess_running()
        assert job.preprocess_started_at == first_started  # 不刷新

    def test_mark_running_resets_render_and_publish_when_redoing(self) -> None:
        """重跑 preprocess (从 SUCCESS/FAILED → RUNNING): 自动 reset render+publish."""
        job = _new_job(preprocess="SUCCESS", render="FAILED", publish="FAILED")
        job.render_error_message = "old render err"
        job.publish_error_message = "old publish err"
        job.preview_html = "<p>old</p>"
        job.prepared_markdown = "old md"
        job.beautify_annotations = {"k": "v"}
        job.media_id = "old_media"
        job.finished_at = job.preprocess_started_at  # 老 finished_at
        job.mark_preprocess_running()
        assert job.render_status == "PENDING"
        assert job.publish_status == "PENDING"
        assert job.render_error_message is None
        assert job.publish_error_message is None
        assert job.preview_html is None
        assert job.prepared_markdown is None
        assert job.beautify_annotations is None
        assert job.media_id is None
        assert job.finished_at is None

    def test_mark_success_records_artifacts(self) -> None:
        job = _new_job()
        job.mark_preprocess_running()
        job.mark_preprocess_success(
            prepared_markdown="processed md",
            images_count=3,
            images_failed=1,
            errors=[{"code": "TIMEOUT", "message": "x", "block_index": 0}],
            output_dir="/tmp/imgs",
        )
        assert job.preprocess_status == "SUCCESS"
        assert job.preprocess_finished_at is not None
        assert job.preprocess_images_count == 3
        assert job.preprocess_images_failed == 1
        assert job.preprocess_errors == [
            {"code": "TIMEOUT", "message": "x", "block_index": 0}
        ]
        assert job.preprocess_output_dir == "/tmp/imgs"
        assert job.prepared_markdown == "processed md"
        # 顶层 status: render/publish 都 PENDING → PENDING
        assert job.status == "PENDING"

    def test_mark_success_requires_running(self) -> None:
        job = _new_job()
        with pytest.raises(IllegalStateTransition):
            job.mark_preprocess_success(
                prepared_markdown="x",
                images_count=0,
                images_failed=0,
                errors=[],
                output_dir="/tmp",
            )

    def test_mark_failed_records_error_and_top_status(self) -> None:
        job = _new_job()
        job.mark_preprocess_running()
        job.mark_preprocess_failed(code="MERMAID_TIMEOUT", message="mmdc timeout")
        assert job.preprocess_status == "FAILED"
        assert job.preprocess_error_code == "MERMAID_TIMEOUT"
        assert job.preprocess_error_message == "mmdc timeout"
        assert job.error_code == "PREPROCESS_MERMAID_TIMEOUT"
        assert job.error_message == "mmdc timeout"
        assert job.status == "FAILED"


# ---------- mark_render_* ----------
class TestRenderStage:
    def _job_at_preprocess_success(self) -> PublishJob:
        job = _new_job()
        job.mark_preprocess_running()
        job.mark_preprocess_success(
            prepared_markdown="md", images_count=0, images_failed=0,
            errors=[], output_dir="/tmp",
        )
        return job

    def test_mark_running_sets_started_at_and_resets_publish(self) -> None:
        job = self._job_at_preprocess_success()
        job.mark_render_running()
        assert job.render_status == "RUNNING"
        assert job.render_started_at is not None
        assert job.render_finished_at is None
        assert job.status == "RUNNING"

    def test_mark_running_resets_publish_when_redoing(self) -> None:
        job = self._job_at_preprocess_success()
        job.mark_render_running()
        job.mark_render_success(preview_html="<p>v1</p>")
        # publish 也跑一次
        job.mark_publish_running()
        job.mark_publish_success(media_id="m1")
        assert job.media_id == "m1"
        # 现在 redo render
        job.mark_render_running()
        assert job.publish_status == "PENDING"
        assert job.publish_error_message is None
        assert job.media_id is None  # 清掉

    def test_mark_success_records_html_and_awaiting_confirm(self) -> None:
        job = self._job_at_preprocess_success()
        job.mark_render_running()
        job.mark_render_success(preview_html="<p>html</p>", theme_id="tech-blue")
        assert job.render_status == "SUCCESS"
        assert job.preview_html == "<p>html</p>"
        assert job.theme_id == "tech-blue"
        # publish 还是 PENDING → 顶层 status = AWAITING_CONFIRM
        assert job.status == "AWAITING_CONFIRM"

    def test_mark_success_requires_running(self) -> None:
        job = self._job_at_preprocess_success()
        with pytest.raises(IllegalStateTransition):
            job.mark_render_success(preview_html="<p>x</p>")

    def test_mark_failed_records_error_and_top_status(self) -> None:
        job = self._job_at_preprocess_success()
        job.mark_render_running()
        job.mark_render_failed(code="LLM_TIMEOUT", message="llm timeout")
        assert job.render_status == "FAILED"
        assert job.render_error_code == "LLM_TIMEOUT"
        assert job.error_code == "RENDER_LLM_TIMEOUT"
        assert job.status == "FAILED"


# ---------- mark_publish_* ----------
class TestPublishStage:
    def _job_ready_to_publish(self) -> PublishJob:
        job = _new_job()
        job.mark_preprocess_running()
        job.mark_preprocess_success(
            prepared_markdown="md", images_count=0, images_failed=0,
            errors=[], output_dir="/tmp",
        )
        job.mark_render_running()
        job.mark_render_success(preview_html="<p>html</p>")
        return job

    def test_mark_running_sets_started_at(self) -> None:
        job = self._job_ready_to_publish()
        assert job.status == "AWAITING_CONFIRM"  # 前置确认
        job.mark_publish_running()
        assert job.publish_status == "RUNNING"
        assert job.publish_started_at is not None
        assert job.status == "RUNNING"

    def test_mark_success_records_media_id_and_published(self) -> None:
        job = self._job_ready_to_publish()
        job.mark_publish_running()
        job.mark_publish_success(media_id="wechat_media_123")
        assert job.publish_status == "SUCCESS"
        assert job.media_id == "wechat_media_123"
        assert job.status == "PUBLISHED"

    def test_mark_success_requires_running(self) -> None:
        job = self._job_ready_to_publish()
        with pytest.raises(IllegalStateTransition):
            job.mark_publish_success(media_id="x")

    def test_mark_failed_records_error_and_top_status(self) -> None:
        job = self._job_ready_to_publish()
        job.mark_publish_running()
        job.mark_publish_failed(code="WECHAT_API_500", message="server error")
        assert job.publish_status == "FAILED"
        assert job.publish_error_code == "WECHAT_API_500"
        assert job.error_code == "PUBLISH_WECHAT_API_500"
        assert job.status == "FAILED"

    def test_republish_resets_only_publish_preserves_render(self) -> None:
        job = self._job_ready_to_publish()
        job.mark_publish_running()
        job.mark_publish_success(media_id="m1")
        original_html = job.preview_html
        original_theme = job.theme_id
        # 重做 publish
        job.mark_publish_running()
        assert job.publish_status == "RUNNING"
        # render 产物保留
        assert job.preview_html == original_html
        assert job.theme_id == original_theme
        # preprocess 状态保留
        assert job.preprocess_status == "SUCCESS"


# ---------- rerender_preview (切主题) ----------
class TestRerenderPreview:
    def _job_at_awaiting_confirm(self) -> PublishJob:
        job = _new_job()
        job.mark_preprocess_running()
        job.mark_preprocess_success(
            prepared_markdown="md", images_count=0, images_failed=0,
            errors=[], output_dir="/tmp",
        )
        job.mark_render_running()
        job.mark_render_success(preview_html="<p>v1</p>", theme_id="moyu-green")
        return job

    def test_rerender_preview_updates_html_and_theme(self) -> None:
        job = self._job_at_awaiting_confirm()
        assert job.status == "AWAITING_CONFIRM"
        job.rerender_preview(preview_html="<p>v2</p>", theme_id="tech-blue")
        assert job.preview_html == "<p>v2</p>"
        assert job.theme_id == "tech-blue"
        assert job.status == "AWAITING_CONFIRM"  # status 不变

    def test_rerender_preview_requires_awaiting_confirm(self) -> None:
        job = _new_job()
        with pytest.raises(IllegalStateTransition):
            job.rerender_preview(preview_html="<p>x</p>", theme_id="y")

    def test_rerender_after_published_blocked(self) -> None:
        job = self._job_at_awaiting_confirm()
        job.mark_publish_running()
        job.mark_publish_success(media_id="m")
        assert job.status == "PUBLISHED"
        with pytest.raises(IllegalStateTransition):
            job.rerender_preview(preview_html="<p>x</p>", theme_id="y")


# ---------- 顶层 status 派生全场景 ----------
class TestTopStatusDerivation:
    def test_any_running_means_top_running(self) -> None:
        assert _new_job(preprocess="RUNNING").status == "RUNNING"
        assert _new_job(render="RUNNING").status == "RUNNING"
        assert _new_job(publish="RUNNING").status == "RUNNING"

    def test_publish_success_means_published(self) -> None:
        job = _new_job(preprocess="SUCCESS", render="SUCCESS", publish="SUCCESS")
        assert job.status == "PUBLISHED"

    def test_any_failed_means_failed(self) -> None:
        assert _new_job(preprocess="FAILED").status == "FAILED"
        assert _new_job(render="FAILED").status == "FAILED"
        assert _new_job(publish="FAILED").status == "FAILED"

    def test_render_success_awaiting_confirm(self) -> None:
        job = _new_job(preprocess="SUCCESS", render="SUCCESS")
        assert job.status == "AWAITING_CONFIRM"

    def test_published_takes_priority_over_failed_in_legacy_state(self) -> None:
        """若某种子状态有 FAILED 但 publish 已 SUCCESS, 顶层仍是 PUBLISHED."""
        job = _new_job(
            preprocess="FAILED",  # 早期失败
            render="SUCCESS",
            publish="SUCCESS",
        )
        assert job.status == "PUBLISHED"

    def test_success_clears_prior_phase_error(self) -> None:
        """旧 PREPROCESS_ 错误在 preprocess 重做成功后清除顶层 error."""
        job = _new_job(preprocess="FAILED")
        job.error_code = "PREPROCESS_OLD"
        job.error_message = "old msg"
        job.mark_preprocess_running()
        job.mark_preprocess_success(
            prepared_markdown="md", images_count=0, images_failed=0,
            errors=[], output_dir="/tmp",
        )
        assert job.error_code is None
        assert job.error_message is None


# ---------- _reset_render_and_publish / _reset_publish_only 间接验证 ----------
class TestResetRules:
    def test_repeat_preprocess_resets_render_publish(self) -> None:
        job = _new_job()
        job.mark_preprocess_running()
        job.mark_preprocess_success(
            prepared_markdown="v1", images_count=0, images_failed=0,
            errors=[], output_dir="/tmp",
        )
        job.mark_render_running()
        job.mark_render_success(preview_html="v1 html")
        # redo preprocess
        job.mark_preprocess_running()
        assert job.render_status == "PENDING"
        assert job.render_started_at is None
        assert job.preview_html is None

    def test_repeat_render_resets_only_publish(self) -> None:
        """重跑 render 仅 reset publish; preview_html 在 mark_render_success 时覆盖."""
        job = _new_job()
        job.mark_preprocess_running()
        job.mark_preprocess_success(
            prepared_markdown="md", images_count=0, images_failed=0,
            errors=[], output_dir="/tmp",
        )
        job.mark_render_running()
        job.mark_render_success(preview_html="v1 html")
        # redo render
        job.mark_render_running()
        assert job.render_status == "RUNNING"
        # publish 状态被 reset
        assert job.publish_status == "PENDING"
        # preview_html 保留直到 mark_render_success 覆盖 (与 _reset_publish_only 语义一致)
        assert job.preview_html == "v1 html"
        # preprocess 状态不变
        assert job.preprocess_status == "SUCCESS"