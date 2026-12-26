"""A long-lived connection to the read-only MCP server, started as a stdio
subprocess (``python -m src.dbchat.mcp_server``).

The MCP SDK is asynchronous and Streamlit is not, so ``McpClient`` runs the
session on its own event loop in a background thread; its methods are
ordinary blocking calls that any Streamlit run can make.
"""

import asyncio
import json
import os
import sys
import threading
from contextlib import AsyncExitStack
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class ToolError(RuntimeError):
    """The MCP tool reported an error (unknown table, database unreachable, ...)."""


class McpClient:
    def __init__(self, database_url, log_path, max_rows=200, timeout_seconds=10.0,
                 call_timeout=None):
        self.database_url = database_url
        self.log_path = Path(log_path)
        self.max_rows = max_rows
        self.timeout_seconds = timeout_seconds
        # A tool call may wait for the database timeout plus start-up time.
        self.call_timeout = call_timeout or (timeout_seconds + 30)
        self.instructions = ""
        self.tools = []
        self._session = None
        self._stack = None
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever,
                                        name="dbchat-mcp", daemon=True)
        self._thread.start()
        self._lock = None  # created on the loop
        # Set when a call timed out: the connection may be stuck, so
        # service.client() replaces this client instead of reusing it.
        self.broken = False

    # ------------------------------------------------------------ plumbing
    def _run(self, coroutine, timeout=None):
        future = asyncio.run_coroutine_threadsafe(coroutine, self._loop)
        try:
            return future.result(timeout or self.call_timeout)
        except TimeoutError:
            future.cancel()
            self.broken = True
            raise ToolError("The database tools did not answer in time. The next try "
                            "starts them again.") from None

    async def _start(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            if self._session is not None:
                return
            stack = AsyncExitStack()
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                errlog = stack.enter_context(open(self.log_path, "a", encoding="utf-8"))
                env = {**os.environ, "DATABASE_URL": self.database_url,
                       "MCP_DB_MAX_ROWS": str(self.max_rows),
                       "MCP_DB_TIMEOUT_SECONDS": str(self.timeout_seconds),
                       "PYTHONPATH": str(ROOT), "PYTHONIOENCODING": "utf-8"}
                params = StdioServerParameters(
                    command=sys.executable, args=["-m", "src.dbchat.mcp_server"],
                    env=env, cwd=str(ROOT))
                read, write = await stack.enter_async_context(stdio_client(params, errlog=errlog))
                session = await stack.enter_async_context(ClientSession(read, write))
                init = await session.initialize()
                self.tools = (await session.list_tools()).tools
            except BaseException:
                await stack.aclose()
                raise
            self.instructions = init.instructions or ""
            self._session, self._stack = session, stack

    async def _stop(self):
        if self._stack is not None:
            stack, self._stack, self._session = self._stack, None, None
            try:
                await stack.aclose()
            except Exception:
                pass

    async def _call(self, name, args):
        if self._session is None:
            await self._start()
        try:
            return await self._session.call_tool(name, args)
        except (ConnectionError, BrokenPipeError, EOFError, OSError):
            # The server process died: start it again and retry once.
            await self._stop()
            await self._start()
            return await self._session.call_tool(name, args)

    # ---------------------------------------------------------- public API
    def start(self):
        """Start the server if needed. Raises when it cannot start."""

        if self._session is None:
            self._run(self._start(), timeout=60)

    def close(self):
        try:
            self._run(self._stop(), timeout=10)
        except Exception:
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)

    @property
    def dialect(self):
        return self.database_url.split(":", 1)[0].split("+", 1)[0]

    def ollama_tools(self):
        """The MCP tools in the function-calling format Ollama expects."""

        self.start()
        return [{"type": "function",
                 "function": {"name": t.name, "description": t.description or "",
                              "parameters": t.input_schema}}
                for t in self.tools]

    def call(self, name, args=None):
        """Call a tool and return its JSON result. Raises ``ToolError`` if
        the tool failed."""

        result = self._run(self._call(name, args or {}))
        text = "\n".join(getattr(c, "text", "") for c in result.content)
        if result.is_error:
            raise ToolError(text or f"Tool {name} failed")
        if result.structured_content is not None:
            return result.structured_content
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text
