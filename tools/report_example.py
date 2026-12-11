"""Write synthetic transcripts shared by the example, tests, and before/after audit."""
import argparse
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path


def write_example(folder, count=24):
    folder.mkdir(parents=True, exist_ok=True)
    for index in range(count):
        brief = "Add a timezone picker to the calendar."
        if index < 11:
            brief += " Done when the selected zone survives a reload."
        if 5 <= index < 11:
            brief += " Run the tests."
        rows = [{"type": "user", "message": {"content": brief}}]

        def tool(name, identifier, **inputs):
            rows.append({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": identifier, "name": name, "input": inputs},
            ]}})

        if index < 14:
            tool("TodoWrite", "plan", todos=[{"content": "Update the picker and add a test", "status": "pending"}])
        for filename in ("calendar.py", "picker.py", "test_calendar.py"):
            tool("Edit", filename, file_path=filename)
        if index < 15:
            tool("Bash", "test", command="pytest -q")
        if index < 13:
            failed = index in (0, 10)
            rows.append({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "test",
                 "content": "1 failed" if failed else "4 passed"},
            ]}, "toolUseResult": {"exitCode": int(failed)}})
        if index < 10:
            tool("Bash", "publish", command="git push")
        rows.append({"type": "assistant", "message": {"content": "Done.", "stop_reason": "end_turn"}})
        start = datetime(2026, 12, 1 + index % 8, 12, tzinfo=timezone.utc)
        for offset, row in enumerate(rows):
            row["timestamp"] = (start + timedelta(seconds=offset)).isoformat()
        (folder / f"example-{index:02d}.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--count", type=int, default=24)
    args = parser.parse_args()
    write_example(args.folder, args.count)
