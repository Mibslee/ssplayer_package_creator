#!/usr/bin/env python3
"""Exchange project instructions and status through a shared local directory."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic, sleep
from uuid import uuid4


STATUSES = ("accepted", "completed", "blocked")


def publish(path, record):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(record, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def requests(root):
    for location in sorted((root / "requests").glob("*.json")):
        request = json.loads(location.read_text(encoding="utf-8"))
        response = root / "replies" / location.name
        reply = json.loads(response.read_text(encoding="utf-8")) if response.is_file() else None
        if reply is not None and (reply.get("id") != request["id"] or reply.get("status") not in STATUSES):
            raise ValueError(f"Unexpected reply for {request['id']}.")
        yield {"request": request, "reply": reply}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("send", "reply", "status", "wait"))
    parser.add_argument("value", nargs="?", help="Message for send, or request ID for reply, status or wait.")
    parser.add_argument("--directory", required=True, type=Path)
    parser.add_argument("--state", choices=STATUSES)
    parser.add_argument("--summary")
    parser.add_argument("--wait-seconds", type=int, default=60)
    args = parser.parse_args()
    root = args.directory.absolute()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in ("requests", "replies"):
        (root / name).mkdir(mode=0o700, exist_ok=True)
    if args.action == "send":
        if not args.value or not args.value.strip():
            parser.error("send requires a message")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        request_id = f"{stamp}-{uuid4().hex[:10]}"
        request = {"id": request_id, "method": "project-instruction", "message": args.value.strip()}
        publish(root / "requests" / f"{request_id}.json", request)
        print(request_id)
        return
    rows = [row for row in requests(root) if not args.value or row["request"]["id"] == args.value]
    if args.value and not rows:
        parser.error("request ID was not found")
    if args.action == "status":
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return
    if args.action == "reply":
        if not args.value or not args.state or not (args.summary and args.summary.strip()):
            parser.error("reply requires a request ID, --state and --summary")
        reply = {"id": args.value, "status": args.state, "summary": args.summary.strip()}
        previous = rows[0]["reply"]
        if previous and previous["status"] != "accepted" and reply != previous:
            parser.error("request already has a final reply")
        publish(root / "replies" / f"{args.value}.json", reply)
        print(json.dumps(reply, ensure_ascii=False))
        return
    if not 1 <= args.wait_seconds <= 900:
        parser.error("wait requires between 1 and 900 seconds")
    deadline = monotonic() + args.wait_seconds
    while True:
        if args.value:
            response = next(row["reply"] for row in requests(root) if row["request"]["id"] == args.value)
            ready = [response] if response and response["status"] != "accepted" else []
        else:
            ready = [row["request"] for row in requests(root) if row["reply"] is None]
        if ready or monotonic() >= deadline:
            print(json.dumps(ready, ensure_ascii=False, indent=2))
            return
        sleep(max(0, min(2, deadline - monotonic())))


if __name__ == "__main__":
    main()
