"""Website confirmation is an admin decision, separate from chat self-linking."""
import asyncio
import copy
from types import SimpleNamespace

from pactbot.identity import Identity


def test_website_link_requires_confirmation_and_revokes_on_change():
    class Agent:
        data = {"by_id": {}, "by_name": {}, "seen": {}}
        async def get_state(self, path):
            return copy.deepcopy(self.data)
        async def put_state(self, path, data, reason):
            self.data = copy.deepcopy(data)
            return True

    async def run():
        agent = Agent()
        league = SimpleNamespace(resolve=lambda tag: tag)
        ids = Identity(agent, league)
        user = SimpleNamespace(id=123, name="Demo", display_name="Demo")
        await ids.link(user, "Demo", "DemoCap")
        assert agent.data["by_id"]["123"] == "DemoCap"
        assert not agent.data["verified_by_id"]
        await ids.link(user, "Demo", "DemoCap", verified=True)
        assert agent.data["verified_by_id"]["123"] == "DemoCap"
        await ids.link(user, "Demo", "DemoCap")
        assert agent.data["verified_by_id"]["123"] == "DemoCap"
        await ids.link(user, "Demo", "Other")
        assert "123" not in agent.data["verified_by_id"]
        await ids.link(user, "Demo", "DemoCap", verified=True)
        await ids.unlink(user, "Demo")
        assert "123" not in agent.data["verified_by_id"]
        assert "123" not in agent.data["by_id"]
    asyncio.run(run())


def test_name_only_confirmation_explains_it_is_not_verified():
    class Agent:
        data = {"by_id": {}, "by_name": {}, "seen": {}}

        async def get_state(self, path):
            return copy.deepcopy(self.data)

        async def put_state(self, path, data, reason):
            self.data = copy.deepcopy(data)
            return True

    async def run():
        agent = Agent()
        ids = Identity(agent, SimpleNamespace(resolve=lambda tag: tag))
        result = await ids.link(None, "Nickname", "DemoTag", verified=True)
        assert "My Pact is not verified" in result
        assert agent.data["by_id"] == {}
        assert agent.data["verified_by_id"] == {}

    asyncio.run(run())
