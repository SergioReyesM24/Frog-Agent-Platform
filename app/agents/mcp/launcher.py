"""Start an MCP subprocess without inheriting agent credentials."""

import os


def main() -> None:
    safe_environment = {
        name: value
        for name, value in os.environ.items()
        if name
        in {
            "PATH",
            "PYTHONPATH",
            "SYSTEMROOT",
            "TEMP",
            "TMP",
            "WINDIR",
        }
    }
    os.environ.clear()
    os.environ.update(safe_environment)

    from app.agents.mcp.server import main as run_server

    run_server()


if __name__ == "__main__":
    main()
