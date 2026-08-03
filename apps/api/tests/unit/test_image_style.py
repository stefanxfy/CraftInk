"""Unit tests for ImageStyle — 文生图风格模板 (migration 0024).

Covers two layers:

1. **Domain** ``ImageStyle.__post_init__`` validation: name 1..120 chars,
   purpose ∈ {COVER, BODY, GENERAL}, prompt non-empty. Pure dataclass
   checks; no DB needed.
2. **Route CRUD** under ``app.adapters.http.routes.image_styles`` driven
   through FastAPI ``TestClient`` with ``_container`` monkey-patched to
   return an in-memory ``FakeImageStyleRepo``. This exercises the real
   wire-format (Pydantic body, query string, status codes, envelope),
   without standing up SQLAlchemy / Postgres.

The repo seam (the route's ``_container(session)`` factory) is the
single thing the route depends on; replacing it lets us skip the DB
while still verifying the HTTP contract.
"""
from __future__ import annotations

import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.adapters.http.errors import install_error_handlers
from app.adapters.http.routes import image_styles as image_styles_route
from app.adapters.http.routes.image_styles import router
from app.domain.imaging.image_style import VALID_PURPOSES, ImageStyle
from app.domain.shared.errors import ValidationError


# ---------------------------------------------------------------------
# Domain validation
# ---------------------------------------------------------------------


class TestImageStyleValidation:
    def test_minimal_valid(self) -> None:
        s = ImageStyle(name="电影感封面", purpose="COVER", prompt="p")
        assert s.purpose == "COVER"
        assert s.aspect_ratio is None
        assert s.is_active is True

    def test_all_three_purposes_accepted(self) -> None:
        for p in VALID_PURPOSES:
            s = ImageStyle(name=f"n-{p}", purpose=p, prompt="p")
            assert s.purpose == p

    @pytest.mark.parametrize("bad_purpose", ["cover", "Cover", "FOO", "image", ""])
    def test_invalid_purpose_rejected(self, bad_purpose: str) -> None:
        with pytest.raises(ValidationError) as exc:
            ImageStyle(name="x", purpose=bad_purpose, prompt="p")
        assert "purpose" in str(exc.value)

    def test_empty_name_rejected(self) -> None:
        with pytest.raises(ValidationError, match="name"):
            ImageStyle(name="", purpose="COVER", prompt="p")

    def test_name_over_120_rejected(self) -> None:
        with pytest.raises(ValidationError, match="name"):
            ImageStyle(name="a" * 121, purpose="COVER", prompt="p")

    def test_name_exactly_120_accepted(self) -> None:
        s = ImageStyle(name="a" * 120, purpose="COVER", prompt="p")
        assert len(s.name) == 120

    def test_empty_prompt_rejected(self) -> None:
        with pytest.raises(ValidationError, match="prompt"):
            ImageStyle(name="x", purpose="COVER", prompt="")


# ---------------------------------------------------------------------
# Route CRUD — driven through TestClient with a fake repo
# ---------------------------------------------------------------------


class FakeImageStyleRepo:
    """In-memory replacement for ImageStyleRepositoryImpl.

    Implements only the methods the route calls: get / list / add /
    update / delete. Stores domain ``ImageStyle`` instances in a dict
    keyed by id.
    """

    def __init__(self) -> None:
        self.rows: dict[uuid.UUID, ImageStyle] = {}

    async def get(self, style_id: uuid.UUID) -> Optional[ImageStyle]:
        return self.rows.get(style_id)

    async def list(
        self, *, only_active: bool = False, purpose: Optional[str] = None
    ) -> list[ImageStyle]:
        out = list(self.rows.values())
        if only_active:
            out = [s for s in out if s.is_active]
        if purpose:
            out = [s for s in out if s.purpose == purpose]
        return out

    async def add(self, style: ImageStyle) -> None:
        # Mimic the real repo: flush propagates server defaults (created_at,
        # updated_at) onto the in-memory object. Routes read those via
        # _to_dict().
        now = datetime.now(timezone.utc)
        if style.created_at is None:
            style.created_at = now
        if style.updated_at is None:
            style.updated_at = now
        self.rows[style.id] = style

    async def update(self, style: ImageStyle) -> None:
        style.updated_at = datetime.now(timezone.utc)
        self.rows[style.id] = style

    async def delete(self, style_id: uuid.UUID) -> None:
        self.rows.pop(style_id, None)


def _build_test_app(repo: FakeImageStyleRepo) -> FastAPI:
    app = FastAPI()
    # The route module uses empty-path operations ("", "/{id}") that need a
    # non-empty mount prefix; the real wiring is at prefix="/image-styles"
    # in app.adapters.http.router. Mirror that here.
    app.include_router(router, prefix="/image-styles")
    install_error_handlers(app)
    return app


@pytest.fixture
def repo() -> FakeImageStyleRepo:
    return FakeImageStyleRepo()


@pytest.fixture
def client(repo: FakeImageStyleRepo, monkeypatch):
    # ``_container(session)`` is a regular module-level factory called inside
    # the route handler — not a FastAPI dependency — so we monkey-patch the
    # symbol in the route module instead of using app.dependency_overrides.
    monkeypatch.setattr(
        image_styles_route, "_container", lambda _session: {"styles": repo}
    )
    app = _build_test_app(repo)
    with TestClient(app) as c:
        yield c


def test_list_empty(client: TestClient) -> None:
    r = client.get("/image-styles")
    assert r.status_code == 200
    assert r.json() == {"data": []}


def test_create_then_get(client: TestClient, repo: FakeImageStyleRepo) -> None:
    r = client.post(
        "/image-styles",
        json={
            "name": "电影感封面",
            "purpose": "COVER",
            "prompt": "电影感封面图,暖色调,黄金时刻光线,胶片质感",
            "aspect_ratio": "16:9",
        },
    )
    assert r.status_code == 201, r.text
    data = r.json()["data"]
    assert data["name"] == "电影感封面"
    assert data["purpose"] == "COVER"
    assert data["prompt"].startswith("电影感")
    assert data["aspect_ratio"] == "16:9"
    assert data["is_active"] is True
    assert data["id"]
    assert data["created_at"]

    # GET by id returns the same row
    r2 = client.get(f"/image-styles/{data['id']}")
    assert r2.status_code == 200
    assert r2.json()["data"]["name"] == "电影感封面"


def test_create_rejects_invalid_purpose(client: TestClient) -> None:
    r = client.post(
        "/image-styles",
        json={"name": "x", "purpose": "cover", "prompt": "p"},
    )
    # Pydantic Literal validation fires first → 422.
    assert r.status_code == 422


def test_create_rejects_empty_prompt(client: TestClient) -> None:
    r = client.post(
        "/image-styles",
        json={"name": "x", "purpose": "COVER", "prompt": ""},
    )
    # Pydantic min_length=1 → 422.
    assert r.status_code == 422


def test_list_filters_by_purpose(client: TestClient, repo: FakeImageStyleRepo) -> None:
    client.post("/image-styles", json={"name": "c1", "purpose": "COVER", "prompt": "p"})
    client.post("/image-styles", json={"name": "b1", "purpose": "BODY", "prompt": "p"})
    client.post("/image-styles", json={"name": "g1", "purpose": "GENERAL", "prompt": "p"})

    r = client.get("/image-styles?purpose=COVER")
    assert r.status_code == 200
    items = r.json()["data"]
    assert len(items) == 1
    assert items[0]["name"] == "c1"

    r2 = client.get("/image-styles?purpose=GENERAL")
    assert len(r2.json()["data"]) == 1
    assert r2.json()["data"][0]["purpose"] == "GENERAL"


def test_update_partial(client: TestClient, repo: FakeImageStyleRepo) -> None:
    r = client.post(
        "/image-styles",
        json={"name": "before", "purpose": "COVER", "prompt": "old prompt"},
    )
    sid = r.json()["data"]["id"]

    r2 = client.patch(
        f"/image-styles/{sid}",
        json={"name": "after", "prompt": "new prompt"},
    )
    assert r2.status_code == 200, r2.text
    data = r2.json()["data"]
    assert data["name"] == "after"
    assert data["prompt"] == "new prompt"
    # Unchanged fields preserved
    assert data["purpose"] == "COVER"
    assert data["is_active"] is True


def test_update_unknown_id_returns_404(client: TestClient) -> None:
    r = client.patch(
        f"/image-styles/{uuid.uuid4()}",
        json={"name": "x"},
    )
    assert r.status_code == 404


def test_get_unknown_id_returns_404(client: TestClient) -> None:
    r = client.get(f"/image-styles/{uuid.uuid4()}")
    assert r.status_code == 404


def test_delete_removes_row(client: TestClient, repo: FakeImageStyleRepo) -> None:
    r = client.post(
        "/image-styles", json={"name": "tmp", "purpose": "GENERAL", "prompt": "p"}
    )
    sid = r.json()["data"]["id"]

    r2 = client.delete(f"/image-styles/{sid}")
    assert r2.status_code == 204
    assert sid not in repo.rows

    r3 = client.get(f"/image-styles/{sid}")
    assert r3.status_code == 404


def test_create_validates_name_length_at_route_layer(client: TestClient) -> None:
    # Pydantic max_length=120 caps the wire-level payload; the domain's
    # __post_init__ raises a clearer ValidationError when constructed
    # directly with an over-long name (covered above).
    r = client.post(
        "/image-styles",
        json={"name": "a" * 121, "purpose": "COVER", "prompt": "p"},
    )
    assert r.status_code == 422


__all__ = []
