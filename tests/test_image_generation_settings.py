import asyncio
import base64
import io
import json
from dataclasses import replace

import httpx
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from app.agents.portraits import GeminiPortraitGenerator, ImageReply, PortraitError
from app.core import image_generation
from app.db.models import LlmCall
from app.main import create_app
from tests.game import run

URL = "/api/admin/image-generation"


def test_check_uses_selected_provider_without_saving_it(client, root, admin, settings, monkeypatch):
    output = io.BytesIO()
    Image.new("RGB", (512, 512), "navy").save(output, "PNG")
    calls = []

    class Generator:
        timeout_seconds = 1

        def __init__(self, model):
            self.model = model

        async def generate(self, description):
            calls.append(self.model)
            return ImageReply(output.getvalue(), "image/png", self.model, cost=0.03, cost_known=True)

    monkeypatch.setattr(image_generation, "GeminiPortraitGenerator", lambda model, **opts: Generator(model))
    client.app.state.local_portrait_backend = (Generator("comfyui/test"), None)
    assert client.put(URL, headers=root, json={"provider": "comfyui"}).status_code == 200
    assert client.post(f"{URL}/check", headers=admin, json={"provider": "gemini"}).status_code == 403

    for provider, model in [("gemini", settings.portrait_model), ("comfyui", "comfyui/test")]:
        response = client.post(f"{URL}/check", headers=root, json={"provider": provider})
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["provider"] == provider and result["model"] == model
        assert result["latency_ms"] >= 0
        data = base64.b64decode(result["preview"].split(",", 1)[1])
        with Image.open(io.BytesIO(data)) as preview:
            assert preview.format == "WEBP" and preview.size == (256, 256)

    assert calls == [settings.portrait_model, "comfyui/test"]
    assert client.get(URL, headers=root).json()["provider"] == "comfyui"

    async def audited(session):
        return (await session.scalars(select(LlmCall).where(LlmCall.purpose == "image_generation_check"))).all()

    assert sorted((c.model, c.cost) for c in run(settings, audited)) == sorted((m, 0.03) for m in calls)


def test_check_rejects_invalid_output_and_reports_provider_permission_error(client, root, monkeypatch):
    class Generator:
        model = "gemini-test"
        timeout_seconds = 1
        error = None

        async def generate(self, description):
            if self.error:
                raise self.error
            return ImageReply(b"\x89PNG\r\n\x1a\n", "image/png", self.model)

    generator = Generator()
    monkeypatch.setattr(image_generation, "GeminiPortraitGenerator", lambda *args, **opts: generator)
    body = {"provider": "gemini"}
    broken = client.post(f"{URL}/check", headers=root, json=body)
    assert broken.status_code == 409
    assert "изображение" in broken.json()["detail"]

    generator.error = PortraitError("provider_error", diagnostics={"provider_http_status": 403})
    blocked = client.post(f"{URL}/check", headers=root, json=body)
    assert blocked.status_code == 409
    assert "403" in blocked.json()["detail"]


def test_image_generation_settings_persist_and_protect_key(client, root, admin, settings, monkeypatch):
    from app.config import DOTENV

    monkeypatch.delitem(DOTENV, "GEMINI_API_KEY", raising=False)
    monkeypatch.delitem(DOTENV, "GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    assert client.get(URL).status_code == 401
    assert client.get(URL, headers=admin).json()["provider"] is None
    assert client.put(URL, headers=admin, json={"provider": "comfyui"}).status_code == 403
    assert client.put(URL, headers=root, json={"provider": "other"}).status_code == 422
    assert client.put(URL, headers=root, json={"provider": "gemini"}).status_code == 409

    monkeypatch.setenv("GEMINI_API_KEY", "test-image-secret")
    saved = client.put(URL, headers=root, json={"provider": "gemini"})
    assert saved.status_code == 200
    assert saved.json()["provider"] == "gemini"
    assert saved.json()["gemini_configured"]
    assert "test-image-secret" not in saved.text

    with TestClient(create_app(replace(settings, portrait_provider="comfyui"))) as restarted:
        assert restarted.get(URL, headers=root).json()["provider"] == "gemini"
        assert restarted.put(URL, headers=root, json={"provider": "comfyui"}).json()["provider"] == "comfyui"

    assert client.get(URL, headers=root).json()["provider"] == "comfyui"


def test_image_provider_routes_enabled_generators_without_translating_gemini(client, root, settings, monkeypatch):
    from app.core.image_generation import image_backend

    state = client.app.state
    local_generator, local_translator = object(), object()
    state.location_artwork_generator = local_generator
    state.location_artwork_translator = local_translator

    async def configured(session):
        return (
            await image_backend(session, state, "location_artwork"),
            await image_backend(session, state, "map_backdrop"),
        )

    assert run(settings, configured) == ((local_generator, local_translator), (None, None))
    monkeypatch.setenv("GEMINI_API_KEY", "test-image-secret")
    assert client.put(URL, headers=root, json={"provider": "gemini"}).status_code == 200
    (generator, translator), disabled = run(settings, configured)
    assert isinstance(generator, GeminiPortraitGenerator)
    assert generator.aspect_ratio == "3:2"
    assert translator is None
    assert disabled == (None, None)
    assert client.put(URL, headers=root, json={"provider": "comfyui"}).status_code == 200
    assert run(settings, configured) == ((local_generator, local_translator), (None, None))


def test_local_selection_rejects_missing_workflow(client, root, settings, tmp_path):
    client.app.state.settings = replace(settings, portrait_comfyui_workflow=tmp_path / "absent.json")

    assert client.put(URL, headers=root, json={"provider": "comfyui"}).status_code == 409
    assert client.get(URL, headers=root).json()["provider"] is None


def test_gemini_uses_the_map_sketch_and_its_proportions():
    output = io.BytesIO()
    Image.new("RGB", (768, 512)).save(output, "PNG")
    sketch = output.getvalue()

    def respond(request):
        payload = json.loads(request.content)
        reference, prompt = payload["input"]
        assert reference["mime_type"] == "image/png"
        assert base64.b64decode(reference["data"]) == sketch
        assert "layout and exits" in prompt["text"]
        assert payload["response_format"]["aspect_ratio"] == "3:2"
        image = {"type": "image", "mime_type": "image/png", "data": reference["data"]}
        return httpx.Response(
            200, json={"status": "completed", "steps": [{"type": "model_output", "content": [image]}]}
        )

    generator = GeminiPortraitGenerator(
        "gemini-3.1-flash-lite-image", api_key="test-only", transport=httpx.MockTransport(respond)
    )
    reply = asyncio.run(generator.generate({}, init_image=sketch, control_image=b"control"))
    assert reply.data == sketch
