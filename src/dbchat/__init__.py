"""DBChat: questions about a SQL database, answered by a local Ollama model
that calls a read-only MCP server (``src/dbchat/mcp_server``).

* ``mcp_server/``  the read-only MCP server (four safety layers in ``db.py``)
* ``mcp_client``   one long-lived stdio session, used from Streamlit's threads
* ``ollama``       streaming chat with tools over Ollama's REST API
* ``agent``        the tool-calling loop; yields one event per step
* ``service``      settings -> connection, shared by the page and the admin page

The page is ``src/dbchat_page.py``; settings are ``settings["dbchat"]``.
"""
