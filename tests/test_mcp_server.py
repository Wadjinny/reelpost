import argparse
import asyncio
import json
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mcp import Client, StdioServerParameters

from mp4util import write_movie
from reelpost import mcp_server
from reelpost.cli import build_parser
from reelpost.config import Settings, save_settings
from test_cli import TOKEN_ENV

# Secrets do not belong in a chat, --paste needs a terminal, and --json is always on.
CLI_ONLY = {
    "help", "json", "paste", "graph_version", "app_id", "app_secret", "config_id", "client_id", "client_secret",
}


def cli_commands(parser, prefix=""):
    groups = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    if not groups:
        return {prefix: {a.dest for a in parser._actions} - CLI_ONLY}
    found = {}
    for name, child in groups[0].choices.items():
        found.update(cli_commands(child, f"{prefix}_{name}".strip("_")))
    return found


class McpServerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # An empty value also stops a developer's .env from supplying a real one.
        env = {**dict.fromkeys(TOKEN_ENV, ""), "REELPOST_CONFIG_DIR": self.tmp.name}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        # The test loop runs in debug mode and logs every child process.
        for name in ("asyncio", "mcp"):
            logger = logging.getLogger(name)
            self.addCleanup(logger.setLevel, logger.level)
            logger.setLevel(logging.CRITICAL)
        self.video = str(write_movie(Path(self.tmp.name) / "clip.mp4", timescale=1000, duration=27000))

    async def call(self, name, **arguments):
        async with Client(mcp_server.server) as client:
            return await client.call_tool(name, arguments)

    async def test_every_command_and_option_has_a_tool(self):
        async with Client(mcp_server.server) as client:
            listed = await client.list_tools()
        tools = {tool.name: set(tool.input_schema["properties"]) for tool in listed.tools}
        # The command line waits for publish, so it has nothing to ask about later.
        self.assertEqual(tools.pop("publish_status"), {"job"})
        self.assertEqual(tools, cli_commands(build_parser()))

    async def test_status_hides_the_token(self):
        save_settings(Settings(page_id="10", page_name="Brand", page_access_token="SECRET-TOKEN-VALUE"))
        result = await self.call("auth_status")
        self.assertFalse(result.is_error)
        self.assertEqual(result.structured_content["result"]["page_name"], "Brand")
        self.assertNotIn("SECRET-TOKEN-VALUE", result.model_dump_json())

    async def test_check_passes_text_through_unchanged(self):
        caption = '--yes "Été" 🎬\nsecond line'
        result = await self.call("check", video=self.video, description=caption, tags=["berlin", "travel"], to=["youtube"])
        self.assertFalse(result.is_error, result.content)
        plan = result.structured_content["result"]
        self.assertTrue(plan["caption"].startswith(caption))
        self.assertIn("#travel", plan["caption"])
        self.assertEqual(plan["targets"], ["youtube"])

    async def test_publish_refuses_without_yes(self):
        result = await self.call("publish", video=self.video, description="Hello")
        self.assertTrue(result.is_error)
        self.assertIn("Refusing to publish without --yes", result.content[0].text)

    async def test_thumbnail_accepts_an_id_that_starts_with_a_dash(self):
        result = await self.call("thumbnail", video_id="-abcdefghij", thumbnail="cover.jpg", to="youtube")
        self.assertTrue(result.is_error)
        self.assertIn("Refusing to set a cover without --yes", result.content[0].text)

    async def test_failed_command_keeps_the_partial_results(self):
        script = "import sys; print('{\"facebook\": {\"video_id\": \"1\"}}'); print('youtube failed', file=sys.stderr); sys.exit(1)"
        real = asyncio.create_subprocess_exec

        async def fake(_python, *_argv, **kwargs):
            return await real(sys.executable, "-c", script, **kwargs)

        with mock.patch("reelpost.mcp_server.asyncio.create_subprocess_exec", fake):
            result = await self.call("publish", video=self.video, yes=True)
        self.assertTrue(result.is_error)
        self.assertIn('"video_id": "1"', result.content[0].text)
        self.assertIn("youtube failed", result.content[0].text)

    async def test_a_long_publish_continues_after_the_call(self):
        gate = Path(self.tmp.name) / "gate"
        script = (
            "import pathlib, sys, time\nprint('uploading', file=sys.stderr, flush=True)\n"
            f"while not pathlib.Path({str(gate)!r}).exists(): time.sleep(0.05)\n"
            "print('{\"facebook\": {\"video_id\": \"1\"}}')"
        )
        real = asyncio.create_subprocess_exec

        async def fake(_python, *_argv, **kwargs):
            return await real(sys.executable, "-c", script, **kwargs)

        with (
            mock.patch("reelpost.mcp_server.asyncio.create_subprocess_exec", fake),
            mock.patch("reelpost.mcp_server.WAIT_SECONDS", 1.5),
        ):
            first = (await self.call("publish", video=self.video, yes=True)).structured_content
            self.assertTrue(first["running"])
            self.assertEqual(first["log"], ["uploading"])
            again = (await self.call("publish_status", job=first["job"])).structured_content
            self.assertTrue(again["running"])
        gate.touch()
        done = (await self.call("publish_status", job=first["job"])).structured_content
        self.assertEqual(done["result"], {"facebook": {"video_id": "1"}})

    async def test_publish_status_only_takes_a_job(self):
        for job in ("../../etc", "0" * 32):
            self.assertTrue((await self.call("publish_status", job=job)).is_error)

    async def test_cancelling_stops_the_command(self):
        started = []
        real = asyncio.create_subprocess_exec

        async def fake(_python, *_argv, **kwargs):
            started.append(await real(sys.executable, "-c", "import time; time.sleep(60)", **kwargs))
            return started[0]

        with mock.patch("reelpost.mcp_server.asyncio.create_subprocess_exec", fake):
            task = asyncio.create_task(mcp_server._run(mock.AsyncMock(), ["auth", "status"]))
            while not started:
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.5)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        await asyncio.wait_for(started[0].wait(), timeout=10)

    async def test_serves_over_stdio(self):
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "reelpost.mcp_server"], env=dict(os.environ)
        )
        async with Client(params) as client:
            result = await client.call_tool("auth_status", {})
        self.assertFalse(result.is_error)
        self.assertFalse(json.loads(result.content[0].text)["result"]["logged_in"])


if __name__ == "__main__":
    unittest.main()
