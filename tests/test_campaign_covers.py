import io
from uuid import uuid4

import pytest
from PIL import Image

from app.agents.portraits import ImageReply, PortraitError
from app.core import image_generation
from app.db.models import Campaign
from tests.test_adventure_drafts import technical_v2_graph
from tests.test_api import invite, register
from tests.test_location_artwork import db


def png():
    output = io.BytesIO()
    Image.new("RGB", (1024, 576), "#446688").save(output, "PNG")
    return output.getvalue()


def _create_v2_project(client, headers):
    draft_id = str(uuid4())
    doc = technical_v2_graph()
    doc["adventure"]["title"] = "Glass islands"
    doc["adventure"]["premise"] = "Туманные горы над долиной."
    saved = client.put(
        f"/api/author/adventure-drafts/{draft_id}",
        headers=headers,
        json={"expected_revision": 0, "document": doc},
    )
    assert saved.status_code == 200, saved.text
    promoted = client.post(
        f"/api/author/adventure-drafts/{draft_id}/project",
        headers=headers,
        json={"expected_revision": saved.json()["revision"]},
    )
    assert promoted.status_code == 200, promoted.text
    return promoted.json()["project_id"]


@pytest.fixture
def cover_world(client, root, tmp_path):
    pid = _create_v2_project(client, root)
    launched = client.post(
        f"/api/author/projects/{pid}/scenario-games",
        headers=root,
        json={"request_key": f"cov-{uuid4()}"},
    )
    assert launched.status_code == 201, launched.text
    cid = launched.json()["campaign_id"]
    data = png()

    class Generator:
        model = "comfyui/test"
        timeout_seconds = 600
        calls = 0
        fail = False

        async def generate(self, description):
            self.calls += 1
            if self.fail:
                raise PortraitError("comfyui_unavailable")
            return ImageReply(data, "image/png", self.model, cost_known=True)

    class Translator:
        timeout_seconds = 20
        payloads = []

        async def translate(self, session, description, campaign_id=None):
            self.payloads.append(description)
            return description

    generator, translator = Generator(), Translator()
    client.app.state.campaign_cover_generator = generator
    client.app.state.campaign_cover_translator = translator
    client.app.state.campaign_cover_media_dir = tmp_path
    return cid, f"/api/campaigns/{cid}/cover", generator, translator, data


def test_owner_generates_once_replay_is_free_and_members_view(client, root, admin, cover_world):
    cid, url, generator, translator, data = cover_world
    assert client.get(url, headers=root).json()["status"] == "idle"
    first = client.post(url, headers=root, json={"request_key": "one"})
    assert first.status_code == 200, first.text
    art = first.json()
    assert art["status"] == "ready" and art["image_url"] and art["thumbnail_url"]
    assert client.post(url, headers=root, json={"request_key": "one"}).json() == art
    assert client.post(url, headers=root, json={"request_key": "two"}).json() == art
    assert generator.calls == 1
    assert set(translator.payloads[0]) == {"identity", "appearance", "personality"}
    assert "Туманные горы" in translator.payloads[0]["appearance"]
    player = register(client, invite(client, root, cid)["token"], "Зритель")
    assert client.get(art["image_url"], headers=player).content == data
    thumb = client.get(art["thumbnail_url"], headers=player)
    assert thumb.headers["content-type"] == "image/webp"
    with Image.open(io.BytesIO(thumb.content)) as image:
        assert image.width <= 640 and image.height <= 360
    assert len(thumb.content) < len(data)
    assert client.get(art["image_url"]).status_code == 401
    assert client.get(art["image_url"], headers=admin).status_code == 404
    assert client.get(art["thumbnail_url"], headers=admin).status_code == 404


def test_players_and_outsiders_cannot_generate(client, root, admin, cover_world):
    cid, url, generator, _, _ = cover_world
    player = register(client, invite(client, root, cid)["token"], "Игрок")
    assert client.get(url, headers=player).json()["can_generate"] is False
    assert client.post(url, headers=player, json={"request_key": "p"}).status_code == 403
    assert client.post(url, headers=admin, json={"request_key": "o"}).status_code == 404
    assert generator.calls == 0


def test_failed_regeneration_keeps_the_ready_cover_and_failed_receipt_is_not_replayed(client, root, cover_world):
    _, url, generator, _, _ = cover_world
    before = client.post(url, headers=root, json={"request_key": "ok"}).json()["image_url"]
    generator.fail = True
    for _ in range(2):
        assert client.post(url, headers=root, json={"request_key": "bad", "regenerate": True}).status_code == 409
    assert generator.calls == 2  # the failed receipt is not replayed
    state = client.get(url, headers=root).json()
    assert state["image_url"] == before and state["status"] == "failed"
    assert client.get(before, headers=root).status_code == 200


def test_changed_intro_marks_cover_stale_until_explicit_regeneration(client, root, cover_world):
    cid, url, generator, _, _ = cover_world
    before = client.post(url, headers=root, json={"request_key": "ok"}).json()["image_url"]

    async def change(session):
        (await session.get(Campaign, cid)).public_intro = "Выжженная пустыня."

    db(client, change)
    assert client.get(url, headers=root).json()["stale"] is True
    assert client.post(url, headers=root, json={"request_key": "reuse"}).json()["image_url"] == before
    after = client.post(url, headers=root, json={"request_key": "new", "regenerate": True}).json()
    assert after["image_url"] != before and after["stale"] is False and generator.calls == 2


def test_cover_urls_in_room_and_home_projections(client, root, cover_world):
    cid, url, _, _, _ = cover_world
    room = client.get(f"/api/campaigns/{cid}", headers=root).json()
    assert room["cover_url"] is None and room["cover_thumbnail_url"] is None
    art = client.post(url, headers=root, json={"request_key": "ok"}).json()
    room = client.get(f"/api/campaigns/{cid}", headers=root).json()
    assert room["cover_url"] == art["image_url"] and room["cover_thumbnail_url"] == art["thumbnail_url"]
    card = next(c for c in client.get("/api/me/campaigns", headers=root).json() if c["id"] == cid)
    assert card["cover_url"] == art["image_url"] and card["cover_thumbnail_url"] == art["thumbnail_url"]


def test_world_without_intro_uses_name_and_unconfigured_generator_conflicts(client, root, cover_world):
    cid, url, generator, translator, _ = cover_world

    async def clear(session):
        (await session.get(Campaign, cid)).public_intro = ""

    db(client, clear)
    assert client.post(url, headers=root, json={"request_key": "named"}).status_code == 200
    assert translator.payloads[0]["appearance"] == "Glass islands"
    client.app.state.campaign_cover_generator = None
    state = client.get(url, headers=root).json()
    assert state["enabled"] is False and state["can_generate"] is False
    assert client.post(url, headers=root, json={"request_key": "none", "regenerate": True}).status_code == 409


def studio_world(client, root):
    pid = _create_v2_project(client, root)
    return {"id": pid}, f"/api/author/projects/{pid}/cover", pid


def test_world_cover_is_drawn_in_the_studio_from_public_text_only(client, root, admin, cover_world):
    _, _, generator, translator, data = cover_world
    project, url, _ = studio_world(client, root)
    assert client.get(url, headers=root).json()["status"] == "idle"
    art = client.post(url, headers=root, json={"request_key": "w1"}).json()
    assert art["status"] == "ready" and art["image_url"].startswith(f"{url}/")
    assert client.get(art["image_url"], headers=root).content == data
    assert client.get(art["thumbnail_url"], headers=root).headers["content-type"] == "image/webp"
    assert client.post(url, headers=root, json={"request_key": "w1"}).json() == art
    assert generator.calls == 1
    sent = str(translator.payloads)
    assert "Туманные горы над долиной." in sent and "SECRET" not in sent
    assert client.get(url, headers=admin).status_code == 404
    assert client.post(url, headers=admin, json={"request_key": "x"}).status_code == 404

    document_url = f"/api/author/projects/{project['id']}/adventure-document"
    saved = client.get(document_url, headers=root).json()
    saved["document"]["adventure"].update(title="Frost islands", premise="Ледяные утёсы у моря.")
    update = client.put(
        document_url, headers=root, json={"expected_revision": saved["revision"], "document": saved["document"]},
    )
    assert update.status_code == 200, update.text
    assert client.get(url, headers=root).json()["stale"] is True
    replacement = client.post(url, headers=root, json={"request_key": "w2", "regenerate": True})
    assert replacement.status_code == 200
    assert translator.payloads[-1] == {
        "identity": "Frost islands", "appearance": "Ледяные утёсы у моря.", "personality": "",
    }


def test_launched_campaign_inherits_the_world_cover_until_it_draws_its_own(client, root, cover_world):
    _, _, generator, _, data = cover_world
    project, url, pid = studio_world(client, root)
    world = client.post(url, headers=root, json={"request_key": "w1"}).json()
    launched = client.post(
        f"/api/adventures/catalog/{pid}/games",
        headers=root,
        json={"request_key": f"g-{uuid4()}"},
    )
    assert launched.status_code == 201, launched.text
    cid = launched.json()["campaign_id"]
    image_id = world["image_url"].rsplit("/", 1)[-1]
    room = client.get(f"/api/campaigns/{cid}", headers=root).json()
    assert room["cover_url"] == f"/api/campaigns/{cid}/cover/{image_id}"
    card = next(c for c in client.get("/api/me/campaigns", headers=root).json() if c["id"] == cid)
    assert card["cover_thumbnail_url"] == room["cover_thumbnail_url"]
    assert client.get(room["cover_url"], headers=root).content == data
    assert client.get(room["cover_thumbnail_url"], headers=root).status_code == 200
    own_url = f"/api/campaigns/{cid}/cover"
    state = client.get(own_url, headers=root).json()
    assert state["inherited"] is True and state["image_url"] == room["cover_url"]
    own = client.post(own_url, headers=root, json={"request_key": "own"}).json()
    assert own["inherited"] is False and own["image_url"] != room["cover_url"]
    assert generator.calls == 2


def test_project_cover_uses_the_globally_selected_generator(client, root, cover_world, monkeypatch):
    _, _, local, translator, _ = cover_world
    _, url, _ = studio_world(client, root)
    cloud = type(local)()
    cloud.model = "gemini/test"

    def cloud_generator(model, *, instructions, aspect_ratio):
        assert aspect_ratio == "16:9"
        assert instructions
        return cloud

    monkeypatch.setenv("GEMINI_API_KEY", "test-only")
    monkeypatch.setattr(image_generation, "GeminiPortraitGenerator", cloud_generator)
    monkeypatch.setattr(image_generation, "local_portrait_backend", lambda state, kind: (local, translator))
    settings_url = "/api/admin/image-generation"

    assert client.put(settings_url, headers=root, json={"provider": "comfyui"}).status_code == 200
    assert client.post(url, headers=root, json={"request_key": "local-cover"}).status_code == 200
    assert local.calls == 1 and len(translator.payloads) == 1 and cloud.calls == 0

    assert client.put(settings_url, headers=root, json={"provider": "gemini"}).status_code == 200
    assert client.post(url, headers=root, json={"request_key": "cloud-cover", "regenerate": True}).status_code == 200
    assert local.calls == 1 and len(translator.payloads) == 1 and cloud.calls == 1


def test_catalog_entry_shows_the_world_cover_thumbnail(client, root, admin, cover_world):
    project, url, version = studio_world(client, root)

    def entry():
        return next(
            e for e in client.get("/api/adventures/catalog", headers=root).json() if e["project_id"] == project["id"]
        )

    assert entry()["cover_thumbnail_url"] is None
    client.post(url, headers=root, json={"request_key": "w1"})
    thumb = entry()["cover_thumbnail_url"]
    assert thumb and thumb.startswith(f"/api/adventures/catalog/{project['id']}/cover/")
    response = client.get(thumb, headers=root)
    assert response.status_code == 200 and response.headers["content-type"] == "image/webp"
    assert client.get(thumb).status_code == 401
    assert client.get(thumb.replace(project["id"], "ap_missing"), headers=root).status_code == 404
    hidden = client.put(f"/api/author/projects/{project['id']}/catalog", headers=root, json={"listed": False})
    assert hidden.status_code == 200, hidden.text
    assert client.get(thumb, headers=root).status_code == 404
