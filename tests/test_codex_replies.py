from types import SimpleNamespace

import pytest

from openswap.attention import tool_key
from openswap.worker.codex_replies import CodexReplies, parse_prompt

THREAD, TURN, ITEM = "thread-a", "turn-a", "call-a"
BASE = {"threadId": THREAD, "turnId": TURN, "itemId": ITEM}
OPTIONS = [{"id": "format", "header": "Format", "question": "Which format?", "isOther": True,
            "options": [{"label": "Text", "description": "Plain"}, {"label": "JSON", "description": "Structured"}]}]
QUESTION = "item/tool/requestUserInput"
APPROVAL = "item/commandExecution/requestApproval"


def test_question_returns_the_original_id_and_label():
    p = parse_prompt(QUESTION, 71, {**BASE, "questions": OPTIONS}, "/work")
    assert p.actions == ("answer", "message")
    assert p.result({"action": "answer", "answers": [{"question": 0, "option": 1}]}) == {
        "answers": {"format": {"answers": ["JSON"]}}}
    assert p.result({"action": "message", "text": "CSV"}) == {"answers": {"format": {"answers": ["CSV"]}}}
    assert not parse_prompt(QUESTION, 71, {**BASE, "questions": [{**OPTIONS[0], "isSecret": True}]}, "/work")


@pytest.mark.parametrize("overrides,actions", [
    ({}, ("allow", "deny")), ({"command": "x" * 200}, ("deny",)),
    ({"environmentId": "remote"}, ("deny",)), ({"cwd": "/other"}, ("deny",)),
    ({"additionalPermissions": {"network": True}}, ("deny",)), ({"command": "cat secret"}, ("deny",)),
    ({"availableDecisions": ["cancel"]}, ("deny",)),
])
def test_only_offered_one_time_decisions(overrides, actions):
    p = parse_prompt(APPROVAL, 9, {**BASE, "cwd": "/work", "environmentId": "local", "command": "pwd",
                                    "availableDecisions": ["accept", "cancel"], **overrides}, "/work")
    assert p.actions == actions
    assert p.result({"action": "deny"}) == {"decision": "cancel"}


def test_resolving_a_request_and_advancing_a_turn_invalidates_taps(tmp_path):
    client = CodexReplies(tmp_path)
    client._joined(THREAD, {"thread": {"id": THREAD, "cwd": "/work", "status": {"type": "idle"}},
                            "initialTurnsPage": {"data": [{"id": TURN}]}})
    finished = SimpleNamespace(kind="finished", entrypoint="", session=THREAD, tool_key=tool_key(TURN))
    assert client.actions(finished) == ["message"]
    client._receive({"method": "turn/started", "params": {"threadId": THREAD, "turn": {"id": "next"}}})
    assert client.actions(finished) == []
    client._receive({"method": QUESTION, "id": 0, "params": {**BASE, "turnId": "next", "questions": OPTIONS}})
    prompt = next(iter(client.prompts.values()))
    item = SimpleNamespace(entrypoint="codex-rpc", session=THREAD, tool_key=prompt.key)
    sent = []
    client._write = sent.append
    assert client.send(item, {"action": "message", "text": "CSV"}, None)
    assert sent == [{"id": 0, "result": {"answers": {"format": {"answers": ["CSV"]}}}}]
    client._receive({"method": "serverRequest/resolved", "params": {"threadId": THREAD, "requestId": 0}})
    assert not client.send(item, {"action": "message", "text": "late"}, None)


def test_an_in_flight_scan_releases_a_thread_that_stopped_before_the_join(tmp_path):
    client = CodexReplies(tmp_path)
    frames = []
    client._write = frames.append
    client.wanted = {THREAD}
    client._scan()
    client._receive({"id": frames[-1]["id"], "result": {"data": [THREAD]}})
    assert frames[-1]["method"] == "thread/resume"
    client.wanted.clear()
    client._receive({"id": frames[-1]["id"], "result": {"thread": {"id": THREAD}}})
    assert frames[-1]["method"] == "thread/unsubscribe" and not client.threads and not client.joining
