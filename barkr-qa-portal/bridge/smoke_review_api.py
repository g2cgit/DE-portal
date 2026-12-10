"""Test the correction workflow against a portal with an isolated runtime directory."""
import argparse
import json
import urllib.error
import urllib.request

from smoke_api import upload, wait_run


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:18080")
    args = parser.parse_args()

    def api(path, method="GET", body=None):
        request = urllib.request.Request(args.base + path, data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json"}, method=method)
        with urllib.request.urlopen(request, timeout=120) as response:
            return json.loads(response.read())

    payload = [{"id": "invalid-uuid", "asset_type": "Watch", "title": "Keep this value"}]
    parent = wait_run(args.base, upload(args.base, "REVIEW_SMOKE_watch.json", json.dumps(payload).encode()))
    assert parent["status"] == "FAILED", parent
    prefix = "/api/runs/" + parent["id"]
    review = api(prefix + "/review")
    assert review["editableCount"] == 1 and len(review["rows"]) == 1
    assert len(review["records"]) == 1 and len(review["records"][0]["fields"]) == 3
    assert review["records"][0]["status"] == "FAILED"
    assert any(field["status"] == "PASSED" for field in review["records"][0]["fields"])
    assert api(prefix + "/review?status=PASSED")["total"] == 0
    row = review["rows"][0]
    assert row["originalValue"] == "invalid-uuid" and row["editable"]
    assert "pointer" not in row
    try:
        api(prefix + "/corrections", "PUT", {"version": 0, "changes": [{"id": "not-a-failed-field", "value": "tamper"}]})
        raise AssertionError("An unauthorized field was accepted")
    except urllib.error.HTTPError as error:
        assert error.code == 400, error
    value = "98400d17-6635-4dd7-9874-df79128ad251"
    request = {"version": 0, "changes": [{"id": row["id"], "value": value}]}
    saved = api(prefix + "/corrections", "PUT", request)
    assert saved["version"] == 1
    corrected = api(prefix + "/corrected-file")
    assert corrected[0]["id"] == value and corrected[0]["title"] == "Keep this value"
    audit = api(prefix + "/review")
    assert audit["rows"][0]["originalValue"] == "invalid-uuid"
    assert audit["rows"][0]["correctionValue"] == value
    assert len(audit["history"]) == 1
    try:
        api(prefix + "/corrections", "PUT", request)
        raise AssertionError("A stale correction revision was accepted")
    except urllib.error.HTTPError as error:
        assert error.code == 409, error
    child = api(prefix + "/rerun", "POST", {"version": 1})
    assert child["parentRunId"] == parent["id"] and child["filename"] == parent["filename"]
    child = wait_run(args.base, child)
    assert child["status"] == "PASSED", child
    assert api("/api/runs/" + child["id"] + "/review")["records"][0]["status"] == "PASSED"
    retained = api(prefix)
    assert retained["status"] == "FAILED" and retained["fileSha256"] == parent["fileSha256"]
    assert child["fileSha256"] != parent["fileSha256"]
    print(json.dumps({"failedRun": parent["id"], "passingRerun": child["id"], "revision": 1, "originalPreserved": True, "auditEntries": len(audit["history"])}))
    print("PASS: review, typed correction, original preservation, corrected download, conflict protection, linked rerun, and real QA success")


if __name__ == "__main__":
    main()
