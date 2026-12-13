import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.core.campaigns import AccessDenied, NotFound, get_viewer
from app.db.models import Campaign, Character, GameSession, Invite, Message, NarrativeState
from app.db.session import make_engine, make_sessionmaker
from tests.authoring_helpers import author
from tests.conftest import login
from tests.test_adventure_drafts import technical_v2_graph


def test_admin_project_directory_shares_metadata_but_keeps_owner_permissions(client, root, admin):
    def account(name, role):
        response = client.post(
            "/api/admin/users", headers=root, json={"name": name, "password": "secret2", "platform_role": role}
        )
        assert response.status_code == 201, response.text
        return login(client, name, "secret2")

    other = account("Other admin", "admin")
    player = account("Player", "player")
    document = technical_v2_graph()

    def create(headers, title):
        path = f"/api/author/adventure-drafts/{uuid4()}"
        content = {**document, "adventure": {**document["adventure"], "title": title}}
        saved = client.put(path, headers=headers, json={"expected_revision": 0, "document": content})
        assert saved.status_code == 200, saved.text
        promoted = client.post(f"{path}/project", headers=headers, json={"expected_revision": saved.json()["revision"]})
        assert promoted.status_code == 200, promoted.text
        return promoted.json()["project_id"]

    own = create(admin, "First project")
    foreign = create(other, "Second project")
    directory = "/api/author/project-directory"
    path = f"/api/author/projects/{own}"

    assert client.get(directory).status_code == 401
    assert client.get(directory, headers=player).status_code == 403
    assert client.put(f"{path}/catalog", headers=admin, json={"listed": False}).status_code == 200

    for headers, editable in [(admin, own), (other, foreign), (root, None)]:
        response = client.get(directory, headers=headers)
        assert response.status_code == 200, response.text
        assert {p["id"]: p for p in response.json()} == {
            own: {"id": own, "title": "First project", "author_name": "Arty", "can_edit": editable == own},
            foreign: {
                "id": foreign,
                "title": "Second project",
                "author_name": "Other admin",
                "can_edit": editable == foreign,
            },
        }

    assert client.get(path, headers=other).status_code == 404
    assert client.get(f"{path}/adventure-document", headers=other).status_code == 404
    assert client.patch(path, headers=other, json={"title": "Unwanted change"}).status_code == 404
    assert client.post(f"{path}/archive", headers=other).status_code == 404
    assert client.patch(path, headers=admin, json={"title": "Renamed project"}).status_code == 200
    assert client.post(f"{path}/archive", headers=admin).status_code == 204
    assert [project["id"] for project in client.get(directory, headers=other).json()] == [foreign]


def test_author_project_is_not_a_game(settings):
    from app.core.authoring.contracts import AuthorProjectCreate
    from app.core.authoring.projects import create_project, require_project

    async def run():
        engine = make_engine(settings.database_url)
        try:
            async with make_sessionmaker(engine)() as session:
                owner = await author(session)
                project = await create_project(session, owner, AuthorProjectCreate(title="World"))
                world = await session.get(Campaign, project.workspace_campaign_id)
                assert world.purpose == "author_workspace"
                assert [seat.role for seat in world.seats] == ["master"]
                assert all(seat.user_id is None for seat in world.seats)
                assert project.draft_revision >= 1
                assert await require_project(session, owner, project.id) is project
                for table in (Character, GameSession, Invite, Message, NarrativeState):
                    assert await session.scalar(select(func.count()).select_from(table)) == 0
                with pytest.raises(NotFound):
                    await get_viewer(session, owner, world.id)
                outsider = await author(session, "outsider")
                with pytest.raises(NotFound):
                    await require_project(session, outsider, project.id)
                player = await author(session, "player", "player")
                with pytest.raises(AccessDenied):
                    await create_project(session, player, AuthorProjectCreate(title="Denied"))
                with pytest.raises(NotFound):
                    await require_project(session, player, project.id)
        finally:
            await engine.dispose()

    asyncio.run(run())


def test_game_api_hides_workspace(client, admin, settings):
    draft_id = str(uuid4())
    doc = technical_v2_graph()
    saved = client.put(
        f"/api/author/adventure-drafts/{draft_id}",
        headers=admin,
        json={"expected_revision": 0, "document": doc},
    )
    assert saved.status_code == 200, saved.text
    promoted = client.post(
        f"/api/author/adventure-drafts/{draft_id}/project",
        headers=admin,
        json={"expected_revision": saved.json()["revision"]},
    )
    assert promoted.status_code == 200, promoted.text
    pid = promoted.json()["project_id"]
    launched = client.post(
        f"/api/author/projects/{pid}/scenario-games",
        headers=admin,
        json={"request_key": f"game-{uuid4()}"},
    )
    assert launched.status_code == 201, launched.text
    game_id = launched.json()["campaign_id"]

    async def prepare():
        engine = make_engine(settings.database_url)
        try:
            async with make_sessionmaker(engine)() as session:
                from app.db.models import AuthorProject

                project = await session.get(AuthorProject, pid)
                assert (await session.get(Campaign, game_id)).purpose == "game"
                return project.workspace_campaign_id
        finally:
            await engine.dispose()

    cid = asyncio.run(prepare())
    response = client.get("/api/campaigns", headers=admin)
    assert response.status_code == 200
    assert game_id in response.text
    assert cid not in response.text
    assert client.get(f"/api/campaigns/{cid}", headers=admin).status_code == 404
    assert client.post(f"/api/campaigns/{cid}/invites", json={}, headers=admin).status_code == 404


def test_narrative_recovery_does_not_claim_author_work(settings):
    from app.core.authoring.contracts import AuthorProjectCreate
    from app.core.authoring.projects import create_project
    from app.db.narrative_jobs import SqlNarrativeJobs
    from tests.narrative_helpers import FakeClock, boundary

    async def run():
        engine = make_engine(settings.database_url)
        try:
            maker = make_sessionmaker(engine)
            async with maker() as session:
                owner = await author(session)
                project = await create_project(session, owner, AuthorProjectCreate(title="World"))
                await session.commit()
                cid = project.workspace_campaign_id
            jobs = SqlNarrativeJobs(maker)
            await jobs.enqueue(boundary(campaign_id=cid))
            assert await jobs.claim(FakeClock()()) is None
        finally:
            await engine.dispose()

    asyncio.run(run())
