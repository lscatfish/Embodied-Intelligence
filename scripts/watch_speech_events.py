"""Subscribe to the PC speech service /v1/events and print every Agent event.

Usage:
    uv run python scripts/watch_speech_events.py [host] [port]

Defaults: host=localhost port=8765. Press Ctrl+C to quit.
"""

from __future__ import annotations

import asyncio
import json
import sys

import websockets


async def main(host: str = "localhost", port: int = 8765) -> None:
    uri = f"ws://{host}:{port}/v1/events"
    print(f"Connecting to {uri} ...")
    async with websockets.connect(uri) as ws:
        print("Connected. Waiting for speech events (Ctrl+C to quit):\n")
        async for message in ws:
            try:
                event = json.loads(message)
                print(json.dumps(event, ensure_ascii=False))
            except json.JSONDecodeError:
                print(message)


if __name__ == "__main__":
    host = sys.argv[1] if len(sys.argv) > 1 else "localhost"
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 8765
    try:
        asyncio.run(main(host, port))
    except KeyboardInterrupt:
        pass
