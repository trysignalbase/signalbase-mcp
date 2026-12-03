import asyncio
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import entry

V3_PROFILES = ("v3", "recruiting_v3", "recruiting_v3_request", "monitoring_v3")
FOUND = {
    "success": True,
    "data": {"status": "verified", "email": "sarah@acme.com", "email_on_company_domain": True, "checked_at": "2026-12-03T12:00:00.000Z", "already_held": False},
    "meta": {"endpoint": "people.email", "creditsUsed": 2, "replayed": False, "operationId": "op-12345678"},
}


def call(arguments, profile="v3", key="stub-key"):
    return asyncio.run(entry._handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "find_email", "arguments": arguments}}, key, profile))["result"]


def test_find_email_is_offered_on_every_v3_profile_and_nowhere_else():
    for profile in V3_PROFILES:
        tools = {tool["name"]: tool for tool in entry._tools_for_profile(profile)}
        assert tools["find_email"]["annotations"]["readOnlyHint"] is False
        assert set(tools["find_email"]["inputSchema"]["properties"]) == {"linkedin_url", "full_name", "company_domain", "operation_id"}
    for profile in ("classic", "hr", "hr_brief", "hr_recruiting"):
        assert "find_email" not in {tool["name"] for tool in entry._tools_for_profile(profile)}


def test_find_email_posts_the_person_once_with_the_callers_retry_key(monkeypatch):
    seen = []
    async def post(endpoint, body, key, operation_id):
        seen.append((endpoint, body, key, operation_id))
        return FOUND
    monkeypatch.setattr(entry, "_post_api", post)
    for profile in V3_PROFILES:
        seen.clear()
        result = call({"linkedin_url": " https://www.linkedin.com/in/sarah-klein ", "operation_id": "op-12345678"}, profile)
        assert not result.get("isError")
        assert seen == [("/people/email", {"linkedin_url": "https://www.linkedin.com/in/sarah-klein"}, "stub-key", "op-12345678")]
        payload = json.loads(result["content"][0]["text"])
        assert payload["status"] == "verified" and payload["email"] == "sarah@acme.com"
        assert payload["credits_used"] == 2 and payload["operation_id"] == "op-12345678"
        assert result["_meta"]["usage"] == {"api_calls": 1, "credits_used": 2, "credits_known": True}


def test_find_email_makes_its_own_retry_key_and_returns_it(monkeypatch):
    seen = []
    async def post(endpoint, body, key, operation_id):
        seen.append(operation_id)
        return {**FOUND, "meta": {"creditsUsed": 0}}
    monkeypatch.setattr(entry, "_post_api", post)
    result = call({"full_name": "Sarah Klein", "company_domain": "acme.com"})
    assert entry.FIND_EMAIL_OPERATION_ID.match(seen[0])
    assert json.loads(result["content"][0]["text"])["operation_id"] == seen[0]


def test_find_email_refuses_without_a_call_when_there_is_nobody_to_look_for(monkeypatch):
    async def no_call(*args, **kwargs):
        raise AssertionError("Unexpected upstream call")
    monkeypatch.setattr(entry, "_post_api", no_call)
    for arguments in ({}, {"full_name": "Sarah Klein"}, {"company_domain": "acme.com"}, {"linkedin_url": "   "}, {"linkedin_url": "https://www.linkedin.com/in/x", "operation_id": "short"}, {"linkedin_url": "https://www.linkedin.com/in/x", "email": "x@acme.com"}):
        result = call(arguments)
        assert result["isError"] is True
        assert result["_meta"]["usage"] == {"api_calls": 0, "credits_used": 0}
    assert call({"linkedin_url": "https://www.linkedin.com/in/x"}, key="")["isError"] is True


def test_find_email_refusal_by_the_app_is_free_and_a_lost_answer_is_unknown(monkeypatch):
    async def no_credits(*args):
        return {"error": True, "status": 402, "body": {"success": False, "error": "Insufficient credits", "code": "insufficient_credits"}}
    monkeypatch.setattr(entry, "_post_api", no_credits)
    result = call({"linkedin_url": "https://www.linkedin.com/in/x"})
    assert result["isError"] is True and "402" in result["content"][0]["text"]
    assert result["_meta"]["usage"] == {"api_calls": 1, "credits_used": 0, "credits_known": True}

    async def broken(*args):
        return {"error": True, "status": 500, "body": {"error": "The lookup failed."}}
    monkeypatch.setattr(entry, "_post_api", broken)
    result = call({"linkedin_url": "https://www.linkedin.com/in/x", "operation_id": "op-12345678"})
    assert result["_meta"]["usage"] == {"api_calls": 1, "credits_used": None, "credits_known": False}
    assert "op-12345678" in result["content"][0]["text"]

    async def lost(*args):
        raise TimeoutError("Response lost after dispatch")
    monkeypatch.setattr(entry, "_post_api", lost)
    result = call({"linkedin_url": "https://www.linkedin.com/in/x", "operation_id": "op-12345678"})
    assert result["isError"] is True and "op-12345678" in result["content"][0]["text"]
    assert result["_meta"]["usage"] == {"api_calls": 1, "credits_used": None, "credits_known": False}
