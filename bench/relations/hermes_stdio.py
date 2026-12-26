"""Exercise two real Hermes MCP clients with scripted calls and a disposable journal."""
import asyncio
from contextlib import asynccontextmanager
import os
from pathlib import Path
import sys
import tempfile


@asynccontextmanager
async def client(executable, db, name):
    from tools.mcp.connection import MCPServerTask

    worker = MCPServerTask("teresis_"+name)
    try:
        await asyncio.wait_for(worker.start(dict(
            command=executable, env={"TERESIS_AGENT_REASONING": "1"}, args=["agent", "--db", str(db), "--session", name],
            sampling={"enabled": False}, elicitation={"enabled": False},
        )), 30)
        session = worker.session
        names = {t.name for t in (await session.list_tools()).tools}
        assert names >= {"memory_sync", "memory_resolve", "memory_cite", "memory_read", "memory_publish"}

        async def invoke(method, error=False, **fields):
            result = await asyncio.wait_for(session.call_tool("memory_"+method, fields), 15)
            response = result.model_dump(by_alias=True)
            assert bool(response.get("isError")) == error, (method, response["content"])
            if not error:
                return response["structuredContent"]

        yield invoke
    finally:
        await worker.shutdown()


async def read(call, request, *keys):
    state = await call("sync")
    assert not state["corrections"]
    return await call("read", request=request, version=state["version"], keys=list(keys))


async def cite(call, key, subject, relation, word):
    fields = dict(scope="ops", subject=subject)
    address, = (await call("resolve", **fields, relations=[relation]))["keys"]
    view = await read(call, "read-"+key+word, key, address)
    note = view["records"][0]
    quote = dict(key=key, id=note["id"], offset=note["text"].encode().index(word.encode()), text=word)
    args = dict(**fields, relation=relation, receipt=view["receipt"], request="cite-"+key+word)
    await call("cite", error=True, **args, quotes=[{**quote, "text": "invented"}])
    saved = await call("cite", **args, quotes=[quote])
    assert saved == await call("cite", **args, quotes=[quote])


QUERY = dict(scope="ops", subject="search", relations=["owner", "contact"])


async def plan(call, person):
    p = await call("resolve", **QUERY)
    assert p["value"] == person and len(p["inputs"]) == 4 and len(p["steps"]) == 2
    observed = await read(call, "inputs-"+person, *p["keys"], "route")
    assert [r["id"] for r in observed["records"]][:-1] == p["inputs"]
    assert not observed["records"][-1]["id"]
    args = dict(request="plan-"+person, receipt=observed["receipt"], key="route",
                text="Contact "+person, inputs=p["inputs"])
    return args, await call("publish", **args)


async def exercise(executable, db):
    async with client(executable, db, "planner") as planner, client(executable, db, "editor") as editor:
        for key, text in (("catalog", "Équipe → design."), ("rotation", "Ask Ari.")):
            r = await read(editor, "open-"+key, key)
            await editor("publish", request="store-"+key, receipt=r["receipt"], key=key, text=text, inputs=[])
        assert (await planner("resolve", **QUERY))["status"] == "missing"
        await cite(planner, "catalog", "search", "owner", "design")
        await cite(planner, "rotation", "design", "contact", "Ari")
        args, saved = await plan(planner, "Ari")
        current = await read(editor, "current", "rotation")
        await editor("publish", request="replace", receipt=current["receipt"], key="rotation",
                     text="Ask Lee.", inputs=[])
        assert (await planner("resolve", **QUERY))["status"] == "missing"
        assert saved == await planner("publish", **args)
        await planner("publish", error=True, **{**args, "request": "stale"})
        changes = (await planner("sync"))["corrections"]
        assert any(x["now"]["key"] == "route" and not x["now"]["id"] for x in changes)

    async with client(executable, db, "planner") as restarted:
        state = await restarted("sync")
        assert state["corrections"] == changes
        await restarted("ack", request="reconsider", version=state["version"])
        assert (await restarted("resolve", **QUERY))["status"] == "missing"
        await cite(restarted, "rotation", "design", "contact", "Lee")
        _, saved = await plan(restarted, "Lee")
    async with client(executable, db, "inspector") as inspector:
        route, = (await read(inspector, "inspect", "route"))["records"]
        assert route["id"] == saved["saved"][0] and route["text"] == "Contact Lee"
        assert route["inputs"] == (await inspector("resolve", **QUERY))["inputs"]


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("Run with assertions enabled and pass the path to the native teresis executable")
    with tempfile.TemporaryDirectory() as folder:
        # Set the profile before importing Hermes. Never use an existing agent session.
        os.environ["HERMES_HOME"] = folder
        from tools.mcp.runtime import shutdown_mcp_servers

        try:
            asyncio.run(exercise(str(Path(sys.argv[1]).absolute()), Path(folder)/"planning.agent"))
        finally:
            shutdown_mcp_servers()
    print("Hermes verified the replacement and its new sources after restart.")
