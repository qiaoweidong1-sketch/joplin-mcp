"""--mock: real FFmpeg + synthetic video, no real Joplin access."""

import argparse
import asyncio
import base64
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import runtime_config as cfg

N, R = "a" * 32, "b" * 32


def child():
    import server

    s = server.j
    s.ROOT = Path(os.environ["TEST_CLIP"]).parent
    clip = Path(os.environ["TEST_CLIP"]).read_bytes()
    s.TOKEN = "mock"

    def stream(method, url, **kw):
        assert method == "GET"
        if url.endswith("/file"):
            response = s.httpx.Response(200, content=clip)
        elif url.endswith("/resources"):
            response = s.httpx.Response(
                200,
                json={"items": [dict(id=R, title="test.mp4", mime="video/mp4", size=len(clip))]},
            )
        elif url.endswith("/folders"):
            response = s.httpx.Response(200, json={"items": []})
        else:
            response = s.httpx.Response(
                200,
                json={
                    "body": "[A](https://example.org/a) https://example.org/a https://example.com/中文。"
                },
            )
        from contextlib import nullcontext

        return nullcontext(response)

    s.stream = stream
    s.mcp.run(transport="stdio")


async def test(clip):
    name = "check.py" if clip else "server.py"
    args = [str(Path(__file__).resolve().with_name(name))]
    env = {
        "JOPLIN_ENABLE_WRITE": os.getenv("JOPLIN_ENABLE_WRITE", "0")
        if "--installed" in sys.argv
        else "0"
    }
    for key in (
        cfg.PORT_KEY,
        cfg.OCR_KEY,
        "JOPLIN_ALLOW_NOTEBOOKS",
        "JOPLIN_DENY_NOTEBOOKS",
        "JOPLIN_DATA_DIR",
        "LOCALAPPDATA",
        "APPDATA",
    ):
        if key in os.environ:
            env[key] = os.environ[key]
    if not clip and "--installed" in sys.argv:
        args.append("--write" if env["JOPLIN_ENABLE_WRITE"] == "1" else "--read-only")
    if clip:
        args.append("--child")
        env["TEST_CLIP"] = str(clip)
    p = StdioServerParameters(command=sys.executable, args=args, env=env)
    async with stdio_client(p) as (r, w), ClientSession(r, w) as c:
        await c.initialize()
        tools = (await c.list_tools()).tools
        print("Tools:", len(tools))
        write = env["JOPLIN_ENABLE_WRITE"] == "1"
        names = {t.name for t in tools}
        always = {"preview_notebook_changes", "list_notebook_backups", "preview_notebook_rollback"}
        writes = {
            "apply_note",
            "apply_batch",
            "create_notebook",
            "add_tag",
            "apply_notebook_changes",
        }
        if (
            len(names) != (38 if write else 33)
            or not always <= names
            or any((name in names) != write for name in writes)
        ):
            raise RuntimeError("工具数量或写入权限与配置不符")
        if (await c.call_tool("list_notebooks", {})).isError:
            raise RuntimeError("读取目录失败，检查 Web Clipper 端口和本机令牌")
        if clip:
            ids = dict(note_id=N, resource_id=R)
            links = await c.call_tool("list_links", dict(note_id=N))
            import json

            assert json.loads(links.content[0].text)["total"] == 2
            info = await c.call_tool("get_video_info", ids)
            assert json.loads(info.content[0].text)["duration_seconds"] == 3
            exported = await c.call_tool("export_resource", ids)
            f = Path(json.loads(exported.content[0].text)["local_path"])
            assert f.read_bytes() == Path(clip).read_bytes()
            f.unlink()
            for tool, opts, num in [
                ("get_video_frame", {"seconds": 1.1}, 1),
                ("extract_frames", {"count": 3}, 3),
            ]:
                res = await c.call_tool(tool, {**ids, **opts})
                pics = [base64.b64decode(x.data) for x in res.content if x.type == "image"]
                assert len(set(pics)) == num and all(x.startswith(b"\xff\xd8") for x in pics), str(
                    res
                )[:250]
            assert (await c.call_tool("get_video_info", dict(note_id=N, resource_id=N))).isError
            assert (await c.call_tool("get_video_frame", dict(**ids, seconds=4))).isError
        print("PASS mock video + links" if clip else "PASS Joplin directory")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="默认仅读取本机目录。--mock 使用合成视频。")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--mock", action="store_true")
    mode.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    mode.add_argument("--installed", action="store_true", help=argparse.SUPPRESS)
    opts = parser.parse_args()
    if opts.child:
        child()
    elif opts.mock:
        from joplin_core import program

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "test.mp4"
            subprocess.run(
                [
                    program("ffmpeg"),
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=size=320x180:rate=10",
                    "-t",
                    "3",
                    "-c:v",
                    "mpeg4",
                    str(p),
                ],
                check=True,
            )
            asyncio.run(test(p))
    else:
        asyncio.run(test(None))
