import json

import httpx
import pytest
from fakes import GROUP, TOKEN

from control.telegram import Telegram

AMIN, STRANGER = 11, 99
NEW_GROUP = -1002


@pytest.mark.anyio
async def test_members_get_in_after_the_group_became_a_supergroup():
    def telegram(request: httpx.Request) -> httpx.Response:
        params = json.loads(request.content)
        if str(params["chat_id"]) == GROUP:
            error = {
                "ok": False,
                "error_code": 400,
                "description": "Bad Request: group chat was upgraded to a supergroup chat",
                "parameters": {"migrate_to_chat_id": NEW_GROUP},
            }
            return httpx.Response(400, json=error)
        status = "member" if params["user_id"] == AMIN else "left"
        return httpx.Response(200, json={"ok": True, "result": {"status": status}})

    tg = Telegram(TOKEN, GROUP, httpx.AsyncClient(transport=httpx.MockTransport(telegram)))
    assert await tg.is_member(AMIN)
    assert tg.chat_id == str(NEW_GROUP)
    assert not await tg.is_member(STRANGER)
