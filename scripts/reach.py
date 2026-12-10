"""Can this container reach these places? The network checks for step 1.5.

Standard library only, so it runs unchanged in the gateway and the agent images
(compose.yaml mounts it read-only at /probe/reach.py).

    python /probe/reach.py URL [URL ...]
        For each URL: REACHED (any HTTP answer at all proves a path exists) or UNREACHABLE,
        with why: the name doesn't resolve, the connection is refused, or it times out.

    python /probe/reach.py --mcp URL [--repeat N]
        Send N MCP server/discover requests and print the median and slowest time: run once
        straight to the tool server and once through the gateway, and the difference is
        roughly what the gateway adds.
"""

import argparse
import json
import socket
import statistics
import sys
import time
import urllib.error
import urllib.request

TIMEOUT_S = 5


def probe(url: str) -> str:
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT_S) as response:  # noqa: S310 (http(s) URLs we pass in)
            return f"REACHED (HTTP {response.status})"
    except urllib.error.HTTPError as exc:
        return f"REACHED (HTTP {exc.code})"  # an error page still came from the other side
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, socket.gaierror):
            return "UNREACHABLE (name not found)"
        if isinstance(reason, ConnectionRefusedError):
            return "UNREACHABLE (connection refused)"
        if isinstance(reason, TimeoutError | socket.timeout):
            return "UNREACHABLE (timed out)"
        return f"UNREACHABLE ({reason})"
    except TimeoutError:
        return "UNREACHABLE (timed out)"


def mcp_timing(url: str, repeat: int) -> str:
    meta = {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientInfo": {"name": "reach", "version": "0"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    body = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "server/discover", "params": {"_meta": meta}}
    ).encode()
    headers = {
        "content-type": "application/json",
        "accept": "application/json, text/event-stream",
        "mcp-protocol-version": "2026-07-28",
        "mcp-method": "server/discover",
        "x-agent-id": "reach-probe",
    }
    times_ms: list[float] = []
    for _ in range(repeat):
        request = urllib.request.Request(url, data=body, headers=headers, method="POST")  # noqa: S310
        started = time.perf_counter()
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:  # noqa: S310
            response.read()
        times_ms.append((time.perf_counter() - started) * 1000)
    return (
        f"{url}: {repeat} requests, median {statistics.median(times_ms):.1f} ms, "
        f"slowest {max(times_ms):.1f} ms"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Network reachability checks (step 1.5).")
    parser.add_argument("urls", nargs="+")
    parser.add_argument("--mcp", action="store_true", help="time MCP requests instead")
    parser.add_argument("--repeat", type=int, default=20)
    args = parser.parse_args()
    for url in args.urls:
        print(mcp_timing(url, args.repeat) if args.mcp else f"{url}: {probe(url)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
