"""Run the mock HighFlow OAuth + MCP server for manual end-to-end testing.

python -m tests.run_mock_server 8555
"""

import sys

from aiohttp import web

from tests.mock_servers import MockState, create_mock_app

if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8555
    web.run_app(create_mock_app(MockState()), host="127.0.0.1", port=port)
