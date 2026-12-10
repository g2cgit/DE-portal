"""Exercise an already-running portal against isolated, clearly named local fixtures."""
import argparse
import json
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path


def request(base, path, data=None, headers=None):
    req = urllib.request.Request(base + path, data=data, headers=headers or {})
    with urllib.request.urlopen(req, timeout=30) as response:
        body = response.read()
        return response.status, json.loads(body) if response.headers.get_content_type() == "application/json" else body


def upload(base, filename, contents):
    boundary = "barkr" + uuid.uuid4().hex
    parts = []
    for key, value in {"mode": "input", "asset": "watch"}.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\nContent-Type: application/json\r\n\r\n'.encode() + contents + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    status, result = request(base, "/api/runs", b"".join(parts), {"Content-Type": "multipart/form-data; boundary=" + boundary})
    assert status == 202, result
    return result


def wait_run(base, run):
    for _ in range(60):
        _, run = request(base, "/api/runs/" + run["id"])
        if run["status"] not in {"RUNNING", "QUEUED"}:
            return run
        time.sleep(0.25)
    raise AssertionError("QA execution did not complete in time")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8080")
    args = parser.parse_args()
    base = args.base
    for path in ["/", "/history", "/reports", "/configuration", "/run"]:
        assert request(base, path)[0] == 200
    assert request(base, "/api/health")[1]["engineAvailable"]
    reports = request(base, "/api/reports")[1]
    assert any(r["legacy"] for r in reports)
    assert request(base, "/api/configuration")[1]["readOnly"]
    _, run = request(base, "/api/runs")
    examples = Path(__file__).resolve().parents[1] / "examples"
    ids = []
    for filename, expected in [("watch_sample.json", "PASSED"), ("watch_invalid_values.json", "FAILED")]:
        run = wait_run(base, upload(base, "SMOKE_" + filename, (examples / filename).read_bytes()))
        ids.append(run["id"])
        assert run["status"] == expected, run
        assert run["counts"]["checks"] > 0, run
        related = [r for r in request(base, "/api/reports")[1] if r["runId"] == run["id"]]
        assert len(related) == 2, related
        preview = request(base, "/api/reports/" + related[0]["id"] + "/preview")[1]
        assert preview["columns"]
        assert request(base, "/api/reports/" + related[0]["id"] + "/download")[0] == 200
        print(json.dumps({"run": run["id"], "status": run["status"], "counts": run["counts"], "reports": len(related)}))
        # The worker clears its active process after writing the terminal event.
        for _ in range(40):
            if not request(base, "/api/health")[1].get("activeRun"):
                break
            time.sleep(0.05)
    run = wait_run(base, upload(base, "SMOKE_invalid.json", b"{broken"))
    ids.append(run["id"])
    assert run["status"] == "FAILED", run
    assert run["stages"][0]["status"] == "FAILED", run
    assert all(s["status"] == "SKIPPED" for s in run["stages"][1:]), run
    assert any(r["runId"] == run["id"] for r in request(base, "/api/reports")[1])
    print(json.dumps({"run": run["id"], "status": run["status"], "downstream": "SKIPPED"}))
    print("PASS: routes, real QA runs, failure gating, saved history, CSV preview and downloads")
    print("Created test runs: " + ", ".join(ids))


if __name__ == "__main__":
    main()
