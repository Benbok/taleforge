from sqlalchemy import select

from app.db.models import Campaign, Character, Seat, User
from app.rules.universal.contracts import UniversalSheet
from app.rules.universal.mechanics import derive
from tests.conftest import login
from tests.game import ok, run


def test_party_member_can_read_another_hero_sheet(client, root, admin, settings):
    ok(client.post("/api/admin/users", headers=root, json={"name": "Mate", "password": "secret1"}), 201)
    mate = login(client, "Mate", "secret1")

    async def seed_campaign(session):
        users = {
            user.name: user.id for user in await session.scalars(select(User).where(User.name.in_(("Arty", "Mate"))))
        }
        campaign = Campaign(name="Party", owner_id=users["Arty"], ruleset_version="1")
        campaign.seats = [
            Seat(role="master", position=0, occupant_type="agent"),
            Seat(role="player", position=1, occupant_type="human", user_id=users["Arty"]),
            Seat(role="player", position=2, occupant_type="human", user_id=users["Mate"]),
        ]
        session.add(campaign)
        await session.flush()
        sheet = UniversalSheet(
            abilities=dict(str=8, dex=12, con=14, int=13, wis=15, cha=10),
            description=dict(name="Ivy", identity="Plant mage"),
        )
        derived = derive(sheet, [])
        hero = Character(
            campaign_id=campaign.id, seat_id=campaign.seats[1].id, owner_user_id=users["Arty"],
            name="Ivy", status="approved", private_backstory="PRIVATE BACKSTORY",
            sheet=sheet.model_dump(mode="json"),
            resources=dict(hp=str(derived.hp_max), energies={key: str(value) for key, value in derived.energy_max.items()}),
        )
        session.add(hero)
        await session.commit()
        return campaign.id, hero.id

    cid, hero_id = run(settings, seed_campaign)
    url = f"/api/campaigns/{cid}/characters/{hero_id}"

    owner = ok(client.get(url, headers=admin))
    response = client.get(url, headers=mate)
    assert response.status_code == 200, response.text
    teammate = response.json()
    for key in ("sheet", "derived", "hp", "energies", "equipment", "learned_abilities"):
        assert teammate[key] == owner[key]
    assert teammate["editable"] is False
    assert "PRIVATE BACKSTORY" not in response.text
    assert teammate.get("combat") is None
    assert teammate.get("exploration") is None
    assert client.get(url, headers=root).status_code == 404

    async def make_draft(session):
        character = await session.get(Character, hero_id)
        character.status = "draft"
        await session.commit()

    run(settings, make_draft)
    assert "sheet" not in ok(client.get(url, headers=mate))
