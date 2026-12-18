import argparse
import hashlib
import json
from pathlib import Path

from hyperion.healthy import build_profile


def main() -> None:
    ap = argparse.ArgumentParser(description="Add one healthy profile to testbeds/<testbed>/healthy.json (decision 31).")
    ap.add_argument("testbed")
    ap.add_argument("profile", choices=["default", "fio", "kvlarge", "kvhigh"])
    ap.add_argument("recording", type=Path, help="no-fault calibration .jsonl with its .json summary beside it")
    ap.add_argument("branch", help="results branch the recording is pushed to")
    ap.add_argument("--testbeds", type=Path, default=Path("testbeds"))
    args = ap.parse_args()
    path = args.testbeds / args.testbed / "healthy.json"
    data = json.loads(path.read_text()) if path.exists() else {"testbed_id": args.testbed, "decision": 31, "profiles": {}, "provenance": {}}
    data["profiles"][args.profile] = build_profile(args.recording)
    data["provenance"][args.profile] = {
        "branch": args.branch,
        "file": f"{args.branch}/calibration/{args.recording.name}",
        "sha256": hashlib.sha256(args.recording.read_bytes()).hexdigest(),
    }
    path.write_text(json.dumps(data, indent=1) + "\n")
    print(f"{path}: {args.profile} from {data['profiles'][args.profile]['windows']} windows")


if __name__ == "__main__":
    main()
